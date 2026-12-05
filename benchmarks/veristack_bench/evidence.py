"""Deterministic MCP evidence construction shared by all evaluation conditions."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from veristack.mcp import dispatch

from .models import BenchTask


def write_task_inputs(task: BenchTask, root: Path) -> dict[str, Path]:
    """Materialize the seeded inputs inside a task-local MCP workspace."""
    root.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    if task.header and task.rows:
        path = root / f"{task.id}.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(task.header)
            writer.writerows(task.rows)
        paths["data"] = path
    if task.calibration and task.evaluation:
        paths["calibration"] = root / f"{task.id}.calibration.jsonl"
        paths["evaluation"] = root / f"{task.id}.evaluation.jsonl"
        for name, records in (("calibration", task.calibration), ("evaluation", task.evaluation)):
            paths[name].write_text(
                "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
            )
    return paths


def build_tool_evidence(task: BenchTask, root: Path) -> dict[str, Any]:
    """Call the real deterministic tool chain and return its unmodified outputs."""
    paths = write_task_inputs(task, root)
    tools: list[dict[str, Any]] = []
    if "scan_data_quality" in task.tools and "data" in paths:
        tools.append(
            {
                "name": "scan_data_quality",
                "result": dispatch(
                    "scan_data_quality",
                    {"path": str(paths["data"]), "workspace": str(root)},
                    root,
                ),
            }
        )
    if "run_verifiable_analysis" in task.tools and "data" in paths:
        arguments: dict[str, Any] = {
            "path": str(paths["data"]),
            "task": task.question,
            "run_id": f"veristack-bench-{task.id}",
        }
        if task.treatment is not None:
            arguments["treatment"] = task.treatment
        if task.outcome is not None:
            arguments["outcome"] = task.outcome
        tools.append(
            {
                "name": "run_verifiable_analysis",
                "result": dispatch("run_verifiable_analysis", arguments, root),
            }
        )
    if "certify_automation_rate" in task.tools and "calibration" in paths:
        tools.append(
            {
                "name": "certify_automation_rate",
                "result": dispatch(
                    "certify_automation_rate",
                    {
                        "calibration_path": str(paths["calibration"]),
                        "evaluation_path": str(paths["evaluation"]),
                        "beta": 0.05,
                    },
                    root,
                ),
            }
        )
    return {
        "task_id": task.id,
        "tools": tools,
        "evidence_ids": [f"tool:{index + 1:02d}" for index in range(len(tools))],
        "expected_analysis_refusal": task.expect_analysis_refusal,
    }


def tool_errors(evidence: dict[str, Any]) -> list[str]:
    """Return tool names that failed, ignoring pre-registered quality refusals."""
    errors: list[str] = []
    for item in evidence["tools"]:
        if item["result"].get("isError") is not True:
            continue
        if (
            item["name"] == "run_verifiable_analysis"
            and evidence["expected_analysis_refusal"] is True
        ):
            continue
        errors.append(item["name"])
    return errors


def tool_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Decode a deterministic tool result for reporting; never alters the result."""
    content = item["result"].get("content") or []
    if not content:
        return {}
    payload = json.loads(content[0]["text"])
    return payload if isinstance(payload, dict) else {}
