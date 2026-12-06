"""Gate a dbt model right after `dbt run`, using the dbt manifest for the relation.

dbt's ``post-hook`` can only emit SQL, so a quality gate that needs to read and
profile the table cannot live inside the hook itself. The supported pattern is a
sidecar step after the run (CI job, Airflow task, orchestration step):

    dbt run --select orders
    python integrations/dbt_post_hook/run_gate.py \
        --manifest target/manifest.json --model orders \
        --source "$WAREHOUSE_DSN" --min-score 80

The manifest supplies the physical relation (database/schema/alias), so the
gate scans exactly what dbt materialised - no hand-maintained table names.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from integrations.gate_core import run_quality_gate

#: manifest node resource types that can be scanned as a table
_RELATION_TYPES = {"model", "seed", "snapshot"}


class ManifestError(ValueError):
    """Raised when the manifest does not contain a scannable relation."""


def resolve_model_relation(manifest: dict[str, Any], model_name: str) -> dict[str, str]:
    """Return ``database``/``schema``/``alias`` for a model, seed or snapshot."""
    nodes = manifest.get("nodes") or {}
    if not isinstance(nodes, dict) or not nodes:
        raise ManifestError("manifest has no nodes")
    candidates: list[dict[str, Any]] = []
    for unique_id, node in nodes.items():
        if not isinstance(node, dict) or node.get("resource_type") not in _RELATION_TYPES:
            continue
        name = str(node.get("name") or "")
        alias = str(node.get("alias") or name)
        if model_name in {name, alias, str(unique_id)}:
            candidates.append(node)
    if not candidates:
        raise ManifestError(f"model not found in manifest: {model_name}")
    if len(candidates) > 1:
        raise ManifestError(
            f"ambiguous model name {model_name!r}: {[node.get('unique_id') for node in candidates]}"
        )
    node = candidates[0]
    database = str(node.get("database") or "")
    schema = str(node.get("schema") or "")
    alias = str(node.get("alias") or node.get("name") or "")
    if not schema or not alias:
        raise ManifestError(f"model {model_name!r} has no schema/alias in the manifest")
    return {"database": database, "schema": schema, "alias": alias}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="path to target/manifest.json")
    parser.add_argument("--model", required=True, help="dbt model/seed/snapshot name")
    parser.add_argument("--source", required=True, help="postgresql:// DSN of the warehouse")
    parser.add_argument("--min-score", type=float, default=80.0)
    parser.add_argument("--max-critical", type=int, default=0)
    parser.add_argument("--workspace", default=None, help="veristack workspace for artifacts")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="resolve the relation from the manifest and print it without scanning",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest_path = Path(args.manifest).expanduser()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"cannot read manifest {manifest_path}: {exc}", file=sys.stderr)
        return 2
    try:
        relation = resolve_model_relation(manifest, args.model)
    except ManifestError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.dry_run:
        print(json.dumps({"model": args.model, "relation": relation}, indent=2))
        return 0
    try:
        result = run_quality_gate(
            args.source,
            table_name=relation["alias"],
            schema=relation["schema"],
            workspace=args.workspace,
            min_score=args.min_score,
            max_critical=args.max_critical,
        )
    except Exception as exc:  # a gate that cannot run must fail the pipeline
        print(f"gate error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 4
    print(json.dumps({**result.to_dict(), "relation": relation}, indent=2))
    if not result.passed:
        print(f"GATE FAILED: {result.reason}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
