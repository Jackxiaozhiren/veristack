"""Measure the interception overhead of the gateway on this machine.

Two measurements on the same process:
  baseline - the downstream backend call alone;
  gateway  - the full path: validate -> policy -> ledger (fsync) -> execute.

Both are reported as P50/P99 wall time over a fixed number of calls, plus the
derived overhead. Numbers are machine-local and are recorded in
``docs/PRODUCTION_ARCHITECTURE.md`` only from an actual run of this script.

Usage:
    uv run python scripts/bench_gateway.py --calls 2000 --workers 1
    uv run python scripts/bench_gateway.py --calls 2000 --workers 8 --out docs/gateway_latency.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from veristack_gateway import AuditLedger, GatewayProxy, PolicyDocument, build_telemetry
from veristack_gateway.store import GatewayStore

POLICY = """
version: 1
tools:
  read_rows:
    decision: ALLOW_READ
    action: read
    gates: []
    timeout_ms: 30000
"""


class NoopBackend:
    def __init__(self) -> None:
        self.calls = 0

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "read_rows",
                "description": "no-op read used to measure interception overhead",
                "inputSchema": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            }
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        return {
            "content": [{"type": "text", "text": json.dumps({"status": "ok"})}],
            "isError": False,
        }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def _summarise(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "mean_ms": round(statistics.fmean(values), 4),
        "p50_ms": round(_percentile(values, 0.50), 4),
        "p95_ms": round(_percentile(values, 0.95), 4),
        "p99_ms": round(_percentile(values, 0.99), 4),
        "max_ms": round(max(values), 4),
    }


def run(calls: int, workers: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="veristack-bench-gateway-") as tmp:
        root = Path(tmp)
        policy_path = root / "policy.yaml"
        policy_path.write_text(POLICY, encoding="utf-8")
        backend = NoopBackend()
        proxy = GatewayProxy(
            policy=PolicyDocument.load(policy_path),
            store=GatewayStore(root / "gw.sqlite3"),
            ledger=AuditLedger(root / "audit.jsonl"),
            telemetry=build_telemetry(state_dir=root / "state", exporter="jsonl"),
            backend=backend,
            workspace=str(root),
        )
        argument = {"path": str(root / "rows.csv")}
        for _ in range(50):  # warm-up
            proxy.call("read_rows", argument)

        def timed(fn: Any) -> float:
            started = time.perf_counter_ns()
            fn()
            return (time.perf_counter_ns() - started) / 1_000_000.0

        baseline: list[float] = []
        gateway: list[float] = []
        for _ in range(calls):
            baseline.append(timed(lambda: backend.call("read_rows", argument)))
            gateway.append(timed(lambda: proxy.call("read_rows", argument)))

        concurrent: list[float] = []
        if workers > 1:
            def task() -> float:
                return timed(lambda: proxy.call("read_rows", argument))

            with ThreadPoolExecutor(max_workers=workers) as pool:
                concurrent = list(pool.map(lambda _: task(), range(calls)))

        verified, detail = proxy.ledger.verify()
        return {
            "calls": calls,
            "workers": workers,
            "baseline_backend": _summarise(baseline),
            "with_gateway": _summarise(gateway),
            "gateway_concurrent": _summarise(concurrent) if concurrent else None,
            "overhead_p50_ms": round(
                _percentile(gateway, 0.50) - _percentile(baseline, 0.50), 4
            ),
            "overhead_p99_ms": round(
                _percentile(gateway, 0.99) - _percentile(baseline, 0.99), 4
            ),
            "ledger": {"verified": verified, "detail": detail},
            "notes": (
                "Single process, local disk, JSONL ledger with fsync per event and SQLite "
                "WAL with one connection per operation. The no-op backend isolates "
                "interception cost from detector cost."
            ),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    result = run(args.calls, args.workers)
    print(json.dumps(result, indent=2))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
