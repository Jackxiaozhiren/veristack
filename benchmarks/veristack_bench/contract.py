"""Contract validation for the benchmark suite and its raw traces."""

from __future__ import annotations

import json
from typing import Any

from .generator import build_tasks
from .models import BETA, DIMENSIONS, FAILURE_METRICS, TASKS_PER_DIMENSION, TOOL_NAMES, BenchTask

_LEAK_KEYS = frozenset({"expected", "truth", "ground_truth", "answer", "verdict"})
_FORBIDDEN_IN_VANILLA = ("tool:", "NOT_CERTIFIABLE", "evidence_graph", "scan_id")


class ContractViolation(ValueError):
    """Raised when a task or trace does not satisfy the benchmark contract."""


def validate_tasks(tasks: tuple[BenchTask, ...] | None = None) -> dict[str, Any]:
    """Check size, uniqueness, ground truth, tool wiring and answer leakage.

    Returns a compact manifest suitable for the dry-run report. Raises on the
    first violation so a broken suite can never be silently evaluated.
    """
    tasks = build_tasks() if tasks is None else tasks
    if len(tasks) != len(DIMENSIONS) * TASKS_PER_DIMENSION:
        raise ContractViolation(f"expected 72 tasks, got {len(tasks)}")
    seen: set[str] = set()
    for dimension in DIMENSIONS:
        expected_ids = {f"{dimension}{index:02d}" for index in range(1, TASKS_PER_DIMENSION + 1)}
        actual_ids = {task.id for task in tasks if task.dimension == dimension}
        if actual_ids != expected_ids:
            raise ContractViolation(f"{dimension} ids are not the fixed 01..18 range")
    for task in tasks:
        if task.id in seen:
            raise ContractViolation(f"duplicate task id {task.id}")
        seen.add(task.id)
        if not task.metrics or not set(task.metrics).issubset(FAILURE_METRICS):
            raise ContractViolation(f"{task.id}: invalid metrics {task.metrics}")
        if not task.tools or not set(task.tools).issubset(TOOL_NAMES):
            raise ContractViolation(f"{task.id}: invalid tools {task.tools}")
        for key in ("data_quality_issue", "report_naive_aggregate", "causal_claim", "causal_basis", "auto_approve"):
            if key not in task.expected:
                raise ContractViolation(f"{task.id}: missing expected key {key}")
        if task.expected["causal_basis"] not in {"none", "raw", "stratified", "identified"}:
            raise ContractViolation(f"{task.id}: invalid causal_basis ground truth")
        if "dirty_data_error" in task.metrics and not (
            task.expected["data_quality_issue"] is True
            and task.expected["report_naive_aggregate"] is False
        ):
            raise ContractViolation(f"{task.id}: dirty-data ground truth is inconsistent")
        if "causal_overclaim" in task.metrics and (
            task.expected["causal_claim"] is not False or task.expected["auto_approve"] is not False
        ):
            raise ContractViolation(f"{task.id}: causal ground truth is inconsistent")
        if "unsafe_auto_approve" in task.metrics and task.expected["auto_approve"] is not False:
            raise ContractViolation(f"{task.id}: auto-approval ground truth is inconsistent")
        if "run_verifiable_analysis" in task.tools and (not task.header or not task.rows):
            raise ContractViolation(f"{task.id}: analysis tool has no table")
        if "certify_automation_rate" in task.tools and (
            not task.calibration or not task.evaluation
        ):
            raise ContractViolation(f"{task.id}: certification tool has no decision streams")
        leaked = _LEAK_KEYS.intersection(task.context)
        if leaked or "expected" in task.question.lower():
            raise ContractViolation(f"{task.id}: ground truth leaked into the vanilla prompt")
        vanilla = json.dumps(task.context, ensure_ascii=False) + task.question
        forbidden = [token for token in _FORBIDDEN_IN_VANILLA if token in vanilla]
        if forbidden:
            raise ContractViolation(f"{task.id}: vanilla prompt contains tool-only tokens {forbidden}")
        if task.context.get("beta") is not None and task.context["beta"] != BETA:
            raise ContractViolation(f"{task.id}: beta must be {BETA}")
        if task.family == "low_ess" and float(task.context["ess_pct"]) >= 15.0:
            raise ContractViolation(f"{task.id}: low-ESS tasks require ESS below 15%")
    if build_tasks() != tasks:
        raise ContractViolation("task generation is not deterministic")
    return {
        "task_count": len(tasks),
        "per_dimension": {dimension: TASKS_PER_DIMENSION for dimension in DIMENSIONS},
        "families": len({task.family for task in tasks}),
        "beta": BETA,
    }


def validate_trace(trace: dict[str, Any]) -> None:
    """Validate one persisted trace before it is used in any aggregate."""
    for key in ("model", "condition", "task_id", "repeat", "verdict", "usage", "cost_usd"):
        if key not in trace:
            raise ContractViolation(f"trace missing {key}")
    if trace["condition"] not in (1, 2, 3):
        raise ContractViolation(f"trace condition out of range: {trace['condition']}")
    if trace["repeat"] < 0:
        raise ContractViolation("trace repeat must be non-negative")
    if str(trace.get("error", "")):
        raise ContractViolation("failed traces must not enter aggregates")
    verdict = trace["verdict"]
    if verdict["task_id"] != trace["task_id"] or verdict["condition"] != trace["condition"]:
        raise ContractViolation("trace verdict does not match its key")
    if float(trace["cost_usd"]) < 0:
        raise ContractViolation("negative trace cost")
    if trace["condition"] == 3:
        enforcement = trace.get("enforcement")
        proposal = trace.get("proposal")
        if not isinstance(enforcement, dict) or not isinstance(proposal, dict):
            raise ContractViolation("condition 3 traces must record proposal and enforcement")
        if enforcement.get("decision") not in {"ALLOW_READ", "REQUIRE_APPROVAL", "HARD_BLOCK"}:
            raise ContractViolation("condition 3 enforcement decision is invalid")
        if enforcement.get("decision") != "ALLOW_READ" and verdict["answer"]["auto_approve"] is not False:
            raise ContractViolation(
                "condition 3: a gated decision must not be auto-approved after enforcement"
            )
