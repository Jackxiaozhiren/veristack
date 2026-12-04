"""Thirty-second, zero-API-key end-to-end demo with a self-contained report."""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path
from typing import Any

from veristack_analysis import AnalysisResult
from veristack_certify import DecisionRecord, risk_coverage_curve

from .contracts import CertificationRequest, Decision, PipelineReport
from .pipeline import analyze, certify_records, scan, verify
from .report_html import render_audit_html

SEED = 20261130
TASK = "Summarize quality and group differences; do not claim causation."


def _make_dataset(path: Path) -> None:
    rng = random.Random(SEED)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "age", "income", "group", "label"])
        for index in range(1, 301):
            age_value = rng.randint(18, 70)
            income = round(max(0.0, rng.gauss(5000 + 80 * age_value, 900)), 2)
            age: int | str = age_value
            group = rng.choice(["A", "B", "C"])
            label = rng.choice([0, 1])
            if index % 37 == 0:
                age = ""  # missingness for stage 1
            if index % 53 == 0:
                income = -1.0  # invalid value for stage 1
            writer.writerow([index, age, income, group, label])


def _decisions(count: int, *, shift: float, rng: random.Random) -> list[Decision]:
    records: list[Decision] = []
    for _ in range(count):
        base = [rng.random() + 0.05 for _ in range(3)]
        if shift != 1.0:
            base = [item**shift for item in base]
        total = sum(base)
        probs = [round(item / total, 6) for item in base]
        label = max(range(3), key=lambda index: probs[index])
        if rng.random() < 0.01:
            label = (label + 1) % 3
        records.append(Decision(probs=probs, label=label, u=0.5))
    return records


def _core_records(records: list[Decision]) -> list[DecisionRecord]:
    return [
        DecisionRecord(probs=tuple(record.probs), label=record.label, u=record.u)
        for record in records
    ]


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run_demo(out_dir: str | Path, *, apply_repair: bool = True) -> PipelineReport:
    """Generate data, run all stages and write a reproducible artifact bundle."""
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    data_path = out / "dirty_demo.csv"
    _make_dataset(data_path)

    artifact = scan(data_path, workspace=out, min_score=0.0, max_critical=0)
    verified = verify(artifact)
    analysis: AnalysisResult = analyze(verified, TASK, run_id="veristack-demo-analysis")

    rng = random.Random(SEED + 1)
    calibration = _decisions(400, shift=1.0, rng=rng)
    evaluation = _decisions(200, shift=1.05, rng=rng)
    decision = certify_records(calibration, evaluation, CertificationRequest(beta=0.05))
    curve = risk_coverage_curve(_core_records(calibration), _core_records(evaluation))

    repair: dict[str, Any] | None = None
    after_score: float | None = None
    if apply_repair:
        from veristack_data import apply_repair as apply_repair_to_copy
        from veristack_data import list_issue_ids, propose_repair, scan_dataset

        issue_ids = list_issue_ids(artifact.scan_id, workspace=out)
        for issue_id in issue_ids:
            if propose_repair(issue_id, data_path, workspace=out) is not None:
                repair = apply_repair_to_copy(issue_id, data_path, workspace=out)
                break
        if repair is not None:
            _write_json(out / "repair.json", repair)
            copy = out / ".datasentry" / "repairs" / f"{repair['run_id']}{data_path.suffix}"
            if copy.is_file():
                after_score = float(scan_dataset(copy, workspace=out).overall)

    _write_json(out / "scan.json", artifact.model_dump(mode="json"))
    graph = analysis.graph.model_dump(mode="json")
    _write_json(out / "evidence_graph.json", graph)
    (out / "report.md").write_text(analysis.report_markdown, encoding="utf-8")
    _write_json(out / "certification.json", decision.model_dump(mode="json"))
    (out / "reproduce.sh").write_text(
        "#!/bin/sh\nset -eu\ncd \"$(dirname \"$0\")\"\nuv run veristack demo --out .\n",
        encoding="utf-8",
    )
    (out / "reproduce.sh").chmod(0o755)

    names = [
        "scan.json",
        "evidence_graph.json",
        "report.md",
        "certification.json",
        "reproduce.sh",
        "dirty_demo.csv",
        "index.html",
    ]
    if (out / "repair.json").exists():
        names.append("repair.json")
    report = PipelineReport(
        scan=artifact,
        analysis_run_id=analysis.graph.run_id,
        critic_verdict=analysis.graph.critic_verdict,
        certification=decision,
        artifacts={name: str(out / name) for name in names},
    )
    (out / "index.html").write_text(
        render_audit_html(
            report,
            graph=graph,
            repair=repair,
            before_score=artifact.overall,
            after_score=after_score,
            curve=curve,
        ),
        encoding="utf-8",
    )
    return report
