"""Unified Veristack CLI: one entry point for all three stages."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .contracts import CertificationRequest, Decision
from .demo import run_demo
from .pipeline import QualityGateRefusal, analyze, certify_records, scan, verify


def _dump(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _read_decisions(path: str | Path) -> list[Decision]:
    records: list[Decision] = []
    with Path(path).open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            payload = json.loads(line)
            try:
                records.append(Decision(**payload))
            except Exception as exc:
                raise ValueError(f"invalid decision on line {line_number}: {exc}") from exc
    return records


def _cmd_scan(args: argparse.Namespace) -> int:
    artifact = scan(
        args.path,
        workspace=args.workspace,
        min_score=args.min_score,
        max_critical=args.max_critical,
    )
    payload = artifact.model_dump(mode="json")
    if args.out:
        out = Path(args.out).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        (out / "scan.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _dump(payload)
    return 0 if artifact.quality_gate_passed else 3


def _cmd_analyze(args: argparse.Namespace) -> int:
    try:
        artifact = scan(
            args.path,
            workspace=args.workspace,
            min_score=args.min_score,
            max_critical=args.max_critical,
        )
        verified = verify(artifact)
        result = analyze(
            verified,
            args.task,
            run_id=args.run_id,
            treatment=args.treatment,
            outcome=args.outcome,
        )
    except QualityGateRefusal as exc:
        print(str(exc), file=sys.stderr)
        return 3
    out = Path(args.out).expanduser().resolve() if args.out else Path.cwd()
    out.mkdir(parents=True, exist_ok=True)
    (out / "evidence_graph.json").write_text(
        json.dumps(result.graph.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out / "report.md").write_text(result.report_markdown, encoding="utf-8")
    _dump({"evidence_graph": str(out / "evidence_graph.json"), "report": str(out / "report.md")})
    return 0


def _cmd_certify(args: argparse.Namespace) -> int:
    calibration = _read_decisions(args.calibration)
    evaluation = _read_decisions(args.evaluation)
    request = CertificationRequest(
        beta=args.beta,
        method=args.method,
        min_eval=args.min_eval,
        drift_detected=args.drift,
    )
    result = certify_records(calibration, evaluation, request)
    payload = result.model_dump(mode="json")
    if args.out:
        out = Path(args.out).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        (out / "certification.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _dump(payload)
    return 0 if result.status == "CERTIFIED" else 4


def _cmd_demo(args: argparse.Namespace) -> int:
    report = run_demo(args.out, apply_repair=args.apply_repair)
    certification = report.certification
    html_path = report.artifacts.get("index.html", "")
    print(
        f"Detect -> Analyze -> Certify | 质量 {report.scan.overall:.1f} "
        f"({report.scan.issue_count} issues) -> critic {report.critic_verdict} "
        f"-> {certification.status}"
    )
    print(f"HTML 报告: {html_path}")
    print(
        f"核心指标: 自动化率 {certification.automation_rate:.3f} · "
        f"观察错误 {certification.observed_error:.4f} · "
        f"误差上界 {certification.error_upper_bound:.4f} (β={certification.beta})"
    )
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp import run_mcp

    return run_mcp(project=args.project)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="veristack", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Stage 1: detect quality issues")
    p_scan.add_argument("path")
    p_scan.add_argument("--workspace")
    p_scan.add_argument("--min-score", type=float, default=50.0)
    p_scan.add_argument("--max-critical", type=int, default=0)
    p_scan.add_argument("--out")
    p_scan.set_defaults(func=_cmd_scan)

    p_analyze = sub.add_parser("analyze", help="Stage 2: evidence-grounded analysis")
    p_analyze.add_argument("path")
    p_analyze.add_argument("--task", required=True)
    p_analyze.add_argument("--workspace")
    p_analyze.add_argument("--min-score", type=float, default=50.0)
    p_analyze.add_argument("--max-critical", type=int, default=0)
    p_analyze.add_argument("--run-id", default="veristack-analysis")
    p_analyze.add_argument("--treatment", help="treatment column for statistical confounder screening")
    p_analyze.add_argument("--outcome", help="outcome column for statistical confounder screening")
    p_analyze.add_argument("--out")
    p_analyze.set_defaults(func=_cmd_analyze)

    p_certify = sub.add_parser("certify", help="Stage 3: conformal certification gate")
    p_certify.add_argument("--calibration", required=True)
    p_certify.add_argument("--evaluation", required=True)
    p_certify.add_argument("--beta", type=float, default=0.05)
    p_certify.add_argument("--method", choices=["aps", "lac"], default="aps")
    p_certify.add_argument("--min-eval", type=int, default=60)
    p_certify.add_argument("--drift", action="store_true")
    p_certify.add_argument("--out")
    p_certify.set_defaults(func=_cmd_certify)

    p_demo = sub.add_parser("demo", help="Run all three stages on seeded synthetic data")
    p_demo.add_argument("--out", default=".veristack/demo")
    p_demo.add_argument(
        "--apply-repair",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="produce a repaired copy for the before/after panel (source is never overwritten)",
    )
    p_demo.set_defaults(func=_cmd_demo)

    p_mcp = sub.add_parser("mcp", help="Run the unified stdio MCP server")
    p_mcp.add_argument("--project", default=None)
    p_mcp.set_defaults(func=_cmd_mcp)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
