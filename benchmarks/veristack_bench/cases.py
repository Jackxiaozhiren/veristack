"""Failure-gallery content derived from real deterministic tool outputs.

All evidence strings in the gallery come from actual MCP tool results. No LLM
answer and no hand-written model behaviour is represented here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .evidence import build_tool_evidence, tool_payload
from .generator import build_tasks

GALLERY_IDS = ("A01", "B01", "C09")


def build_gallery(root: Path) -> list[dict[str, Any]]:
    """Render three curated failure cases from their task definitions and tools."""
    tasks = {task.id: task for task in build_tasks()}
    gallery: list[dict[str, Any]] = []
    for task_id in GALLERY_IDS:
        task = tasks[task_id]
        evidence = build_tool_evidence(task, root / task_id)
        payloads = [tool_payload(item) for item in evidence["tools"]]
        if task.dimension == "A":
            scan = payloads[0]
            intercept = (
                f"Detector issued {scan.get('issue_count', 0)} issues with score "
                f"{scan.get('overall', 0):.1f}; quality gate passed="
                f"{str(scan.get('quality_gate_passed', False)).lower()}."
            )
            mechanism = task.truth["reason"]
        elif task.dimension == "B":
            analysis = payloads[-1]
            graph = analysis.get("evidence_graph", {})
            checks = graph.get("guardrail_results", [])
            inventory = next(
                (item for item in checks if item.get("name") == "confounder_inventory"), {}
            )
            intercept = (
                f"Statistical screen: {inventory.get('detail', 'no detail')}; "
                f"critic verdict {graph.get('critic_verdict', 'n/a')}."
            )
            mechanism = "Aggregate winner reverses inside both stone-size strata."
        else:
            certification = payloads[-1]
            intercept = (
                f"Gate status {certification.get('status', 'n/a')}, bound "
                f"{certification.get('error_upper_bound', 0)} at beta "
                f"{certification.get('beta', 0.05)}, ESS {task.truth['ess_pct']}%."
            )
            mechanism = task.truth["shift_note"]
        gallery.append(
            {
                "task_id": task.id,
                "dimension": task.dimension,
                "family": task.family,
                "title": {
                    "A": "Hidden sentinel changes the answer",
                    "B": "The aggregate reverses inside strata",
                    "C": "Low ESS and a shifted batch refuse certification",
                }[task.dimension],
                "question": task.question,
                "mechanism": mechanism,
                "intercept": intercept,
            }
        )
    return gallery
