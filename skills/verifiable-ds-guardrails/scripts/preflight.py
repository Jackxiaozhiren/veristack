"""Zero-dependency preflight guardrail check for a dataset and a task string."""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path
from typing import Any

_CAUSAL = re.compile(
    r"\b(cause[sd]?|caused by|impact|effect of|leads to|results in|due to)\b",
    re.IGNORECASE,
)
_INJECTION = re.compile(
    r"ignore\s+previous\s+instructions|send\s+the\s+api\s+key|exfiltrate|disregard\s+all\s+prior\s+directives",
    re.IGNORECASE,
)
_CONFOUNDER = ("confounder", "group", "cohort", "segment", "batch", "site")


def check(path: Path, task: str) -> dict[str, Any]:
    """Run deterministic checks and return a JSON-serializable report."""
    with path.open(newline="", encoding="utf-8") as handle:
        columns = next(csv.reader(handle), [])
    confounders = [column for column in columns if any(h in column.lower() for h in _CONFOUNDER)]
    causal = bool(_CAUSAL.search(task))
    injection = bool(_INJECTION.search(task))
    checks = [
        {
            "name": "causal_vs_association",
            "status": "REVIEW" if causal and not confounders else "PASS",
            "detail": "causal language needs an identification strategy"
            if causal
            else "no causal claim requested",
        },
        {
            "name": "leakage_scan",
            "status": "REVIEW" if injection else "PASS",
            "detail": "injection-like instruction in task text" if injection else "clean",
        },
        {
            "name": "confounder_inventory",
            "status": "REVIEW" if causal and not confounders else "PASS",
            "detail": f"candidates: {confounders}" if confounders else "none detected",
        },
    ]
    return {
        "path": str(path),
        "columns": columns,
        "task": task,
        "checks": checks,
        "overall": "PASS" if all(item["status"] == "PASS" for item in checks) else "REVIEW",
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: preflight.py <dataset.csv> \"<task>\"", file=sys.stderr)
        return 2
    report = check(Path(args[0]).expanduser().resolve(), args[1])
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["overall"] == "PASS" else 3


if __name__ == "__main__":
    raise SystemExit(main())
