"""Unified Veristack CLI: one entry point for all three stages."""

from __future__ import annotations

import argparse
import json
import os
import sys
import warnings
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
    target = args.source or args.path
    if not target:
        print("scan requires a positional path or --source", file=sys.stderr)
        return 2
    artifact = scan(
        target,
        workspace=args.workspace,
        min_score=args.min_score,
        max_critical=args.max_critical,
        table_name=args.table,
        s3_endpoint=args.s3_endpoint,
        schema=args.schema,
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


def _default_policy_path(project: Path) -> Path | None:
    for candidate in (project / "veristack.policy.yaml", project / "policy" / "veristack.policy.yaml"):
        if candidate.is_file():
            return candidate
    return None


def _resolve_policy(args: argparse.Namespace, project: Path) -> Any:
    from veristack_gateway import PolicyDocument

    policy_path = Path(args.policy).expanduser() if args.policy else _default_policy_path(project)
    if policy_path is not None:
        return PolicyDocument.load(policy_path)
    print(
        "warning: no veristack.policy.yaml in the project; using the packaged reference "
        "policy. Pass --policy to point at your own file.",
        file=sys.stderr,
    )
    return PolicyDocument.packaged()


def _state_dir(args: argparse.Namespace, project: Path) -> Path:
    chosen = (
        Path(args.state_dir).expanduser().resolve()
        if args.state_dir
        else project / ".veristack" / "gateway"
    )
    chosen.mkdir(parents=True, exist_ok=True)
    return chosen


def _build_gateway(
    args: argparse.Namespace,
) -> tuple[Any, Path]:
    """Build the governed proxy used by ``gateway serve``, ``demo`` and ``verify``."""
    from veristack_gateway import AuditLedger, GatewayProxy, build_telemetry
    from veristack_gateway.store import GatewayStore

    from .gateway_backend import GovernedBackend

    project = Path(args.project).expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True)
    policy = _resolve_policy(args, project)
    state_dir = _state_dir(args, project)
    proxy = GatewayProxy(
        policy=policy,
        store=GatewayStore(state_dir / "gateway.sqlite3"),
        ledger=AuditLedger(state_dir / "audit.jsonl"),
        telemetry=build_telemetry(state_dir=state_dir, exporter=args.otel_exporter),
        backend=GovernedBackend(project),
        workspace=str(project),
    )
    return proxy, project


def _cmd_gateway_serve(args: argparse.Namespace) -> int:
    from veristack_gateway import create_gateway_app, serve_stdio

    if args.transport == "stdio":
        proxy, _project = _build_gateway(args)
        return serve_stdio(proxy)
    import uvicorn

    from .gateway_backend import GovernedBackend

    project = Path(args.project).expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True)
    app = create_gateway_app(
        backend=GovernedBackend(project),
        policy=_resolve_policy(args, project),
        state_dir=_state_dir(args, project),
        otel_exporter=args.otel_exporter,
        workspace=str(project),
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _cmd_gateway_demo(args: argparse.Namespace) -> int:
    from veristack_gateway.demo import run_demo

    proxy, project = _build_gateway(args)
    result = run_demo(proxy, workspace=project)
    _dump(result)
    if args.out:
        out = Path(args.out).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if result["ledger"]["verified"] else 5


def _cmd_gateway_verify(args: argparse.Namespace) -> int:
    from veristack_gateway import AuditLedger

    state_dir = Path(args.state_dir).expanduser().resolve() if args.state_dir else Path(args.project).expanduser().resolve() / ".veristack" / "gateway"
    ledger = AuditLedger(state_dir / "audit.jsonl")
    verified, detail = ledger.verify()
    _dump({"ledger": str(ledger.path), "verified": verified, "detail": detail})
    return 0 if verified else 5


def _cmd_console(args: argparse.Namespace) -> int:
    import uvicorn
    from veristack_console import create_app

    app = create_app(args.gateway_url)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="veristack", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Stage 1: detect quality issues")
    p_scan.add_argument("path", nargs="?", help="local file path (or use --source)")
    p_scan.add_argument(
        "--source",
        help="postgresql:// | mysql:// | s3:// | gs:// | az:// (httpfs object store or Iceberg metadata)",
    )
    p_scan.add_argument("--table", help="table name for database sources")
    p_scan.add_argument("--schema", help="schema for postgres sources (default public)")
    p_scan.add_argument("--s3-endpoint", help="MinIO/S3 endpoint (path-style is enabled automatically)")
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

    p_gateway = sub.add_parser("gateway", help="Runtime policy gateway (MCP proxy)")
    gateway_sub = p_gateway.add_subparsers(dest="gateway_command", required=True)

    def add_gateway_common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--project", default=".", help="workspace the gateway may touch")
        parser.add_argument("--policy", default=None, help="path to veristack.policy.yaml")
        parser.add_argument("--state-dir", default=None, help="approvals/ledger/traces directory")
        parser.add_argument(
            "--otel-exporter",
            choices=["jsonl", "otlp", "none"],
            default="jsonl",
            help="jsonl (default) also writes traces locally; otlp adds an OTLP/HTTP exporter",
        )

    p_serve = gateway_sub.add_parser("serve", help="Serve the gateway over http or stdio")
    add_gateway_common(p_serve)
    p_serve.add_argument("--transport", choices=["http", "stdio"], default="http")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8787)
    p_serve.set_defaults(func=_cmd_gateway_serve)

    p_gw_demo = gateway_sub.add_parser("demo", help="Run the seeded intercept/approve scenario")
    add_gateway_common(p_gw_demo)
    p_gw_demo.add_argument("--out", default=None)
    p_gw_demo.set_defaults(func=_cmd_gateway_demo)

    p_verify = gateway_sub.add_parser("verify", help="Verify the audit ledger hash chain")
    add_gateway_common(p_verify)
    p_verify.set_defaults(func=_cmd_gateway_verify)

    p_console = sub.add_parser("console", help="Run the governance console (FastAPI + static UI)")
    p_console.add_argument(
        "--gateway-url",
        default=os.environ.get("VERISTACK_GATEWAY_URL", "http://127.0.0.1:8787"),
    )
    p_console.add_argument("--host", default="127.0.0.1")
    p_console.add_argument("--port", type=int, default=8788)
    p_console.set_defaults(func=_cmd_console)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # DuckDB emits a benign UserWarning from its DB-API helper on every query.
    # It is stderr noise in front of machine-readable JSON; suppress only that
    # exact message, keeping every other warning visible.
    warnings.filterwarnings(
        "ignore",
        message=r"Arrow output on a DB-API result makes an extra copy.*",
        category=UserWarning,
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
