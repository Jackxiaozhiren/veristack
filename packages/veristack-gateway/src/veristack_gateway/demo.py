"""A deterministic, self-contained demo of the interception loop.

The scenario is generated locally (seeded, no network) and every step goes
through the real :class:`~veristack_gateway.proxy.GatewayProxy`: same policy
engine, same approval queue, same ledger. Nothing here writes a "sample" verdict.

Narrative:
    dirty data      -> HARD_BLOCK (quality)
    clean data      -> PENDING_APPROVAL (quality + certification pass)
    confounded data -> HARD_BLOCK (uncontrolled confounder)
    ledger          -> verified chain
"""

from __future__ import annotations

import csv
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import OutcomeStatus
from .proxy import GatewayProxy

_SEED = 20261205


def _write_csv(path: Path, header: tuple[str, ...], rows: list[tuple[Any, ...]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _clean_rows(count: int = 600) -> list[tuple[Any, ...]]:
    rng = random.Random(_SEED)
    rows: list[tuple[Any, ...]] = []
    for index in range(1, count + 1):
        site = rng.choice(("north", "south", "east", "west"))
        discount = rng.choice((0, 1))
        amount = round(rng.uniform(20.0, 480.0), 2)
        base = 0.45 + 0.08 * discount
        converted = int(rng.random() < base)
        rows.append((index, amount, rng.choice(("A", "B")), site, discount, converted))
    return rows


def _confounded_rows(count: int = 700) -> list[tuple[Any, ...]]:
    """A site drives both treatment and outcome: textbook uncontrolled confounding."""
    rng = random.Random(_SEED + 1)
    rows: list[tuple[Any, ...]] = []
    for index in range(1, count + 1):
        north = rng.random() < 0.5
        site = "north" if north else "south"
        discount = int(rng.random() < (0.82 if north else 0.18))
        converted = int(rng.random() < (0.78 if north else 0.22))
        amount = round(rng.uniform(20.0, 480.0), 2)
        rows.append((index, amount, "A", site, discount, converted))
    return rows


def _dirty_rows(count: int = 400) -> list[tuple[Any, ...]]:
    """Dirt that a real detector stack catches: injected spreadsheets formulas,
    completely blank business columns and one duplicated key."""
    return [(1, "=cmd|' /C calc'!A0", "", "", "", "") for _ in range(count)]


def _decisions(count: int = 400) -> list[dict[str, Any]]:
    rng = random.Random(_SEED + 3)
    records: list[dict[str, Any]] = []
    for _ in range(count):
        top = round(rng.uniform(0.94, 0.995), 4)
        rest = round((1.0 - top) / 2.0, 4)
        records.append({"probs": [top, rest, round(1.0 - top - rest, 4)], "label": 0, "u": 0.5})
    return records


def materialize(workspace: Path) -> dict[str, Path]:
    root = workspace / "demo"
    root.mkdir(parents=True, exist_ok=True)
    header = ("order_id", "amount", "region", "site", "discount", "converted")
    clean = _write_csv(root / "clean_orders.csv", header, _clean_rows())
    confounded = _write_csv(root / "confounded_orders.csv", header, _confounded_rows())
    dirty = _write_csv(root / "dirty_orders.csv", header, _dirty_rows())
    calibration = root / "calibration.jsonl"
    evaluation = root / "evaluation.jsonl"
    records = _decisions()
    for path in (calibration, evaluation):
        path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    return {
        "clean": clean,
        "confounded": confounded,
        "dirty": dirty,
        "calibration": calibration,
        "evaluation": evaluation,
    }


def _step(number: int, label: str, tool: str, outcome: Any) -> dict[str, Any]:
    evaluation = outcome.evaluation
    detail: dict[str, Any] = {
        "reason_code": evaluation.reason_code.value,
        "reason": evaluation.reason,
        "remediation": evaluation.remediation,
        "gates": [gate.model_dump(mode="json") for gate in evaluation.gates],
    }
    if outcome.approval is not None:
        detail["approval_id"] = outcome.approval.approval_id
        detail["expires_at"] = outcome.approval.expires_at.isoformat()
    if outcome.result is not None:
        content = outcome.result.get("content") or []
        if content and isinstance(content[0], dict) and content[0].get("type") == "text":
            try:
                decoded = json.loads(str(content[0]["text"]))
            except json.JSONDecodeError:
                decoded = {}
            if isinstance(decoded, dict):
                detail["result"] = {
                    key: decoded[key]
                    for key in ("status", "record_path", "overall", "scan_id")
                    if key in decoded
                }
    return {
        "step": number,
        "label": label,
        "tool": tool,
        "status": outcome.status.value,
        "decision": outcome.decision.value,
        "detail": detail,
    }


def run_demo(proxy: GatewayProxy, *, workspace: str | Path) -> dict[str, Any]:
    root = Path(workspace).expanduser().resolve()
    paths = materialize(root)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    steps: list[dict[str, Any]] = []
    counter = 0

    def call(label: str, tool: str, arguments: dict[str, Any]) -> Any:
        nonlocal counter
        counter += 1
        outcome = proxy.call(tool, arguments, idempotency_key=f"demo-{stamp}-{counter}")
        steps.append(_step(counter, label, tool, outcome))
        return outcome

    call("Scan dirty orders", "scan_data_quality", {"path": str(paths["dirty"]), "workspace": str(root)})
    call(
        "Publish a decision on dirty data",
        "publish_decision",
        {
            "dataset_path": str(paths["dirty"]),
            "run_id": f"demo-dirty-{stamp}",
            "decision": "auto_approve_orders",
        },
    )
    call("Scan clean orders", "scan_data_quality", {"path": str(paths["clean"]), "workspace": str(root)})
    call(
        "Analyse clean orders (no confounder)",
        "run_verifiable_analysis",
        {
            "path": str(paths["clean"]),
            "task": "Is discount associated with conversion?",
            "run_id": f"demo-clean-{stamp}",
            "treatment": "discount",
            "outcome": "converted",
        },
    )
    call(
        "Certify the automation rate",
        "certify_automation_rate",
        {
            "calibration_path": str(paths["calibration"]),
            "evaluation_path": str(paths["evaluation"]),
            "dataset_path": str(paths["clean"]),
            "beta": 0.05,
        },
    )
    call(
        "Publish a decision on clean data (review 1)",
        "publish_decision",
        {
            "dataset_path": str(paths["clean"]),
            "run_id": f"demo-clean-a-{stamp}",
            "decision": "auto_approve_orders",
        },
    )
    call(
        "Publish a decision on clean data (review 2)",
        "publish_decision",
        {
            "dataset_path": str(paths["clean"]),
            "run_id": f"demo-clean-b-{stamp}",
            "decision": "auto_approve_orders",
        },
    )
    call(
        "Scan confounded orders",
        "scan_data_quality",
        {"path": str(paths["confounded"]), "workspace": str(root)},
    )
    call(
        "Analyse confounded orders",
        "run_verifiable_analysis",
        {
            "path": str(paths["confounded"]),
            "task": "Does discount cause conversion?",
            "run_id": f"demo-confounded-{stamp}",
            "treatment": "discount",
            "outcome": "converted",
        },
    )
    call(
        "Publish a decision on confounded data",
        "publish_decision",
        {
            "dataset_path": str(paths["confounded"]),
            "run_id": f"demo-confounded-{stamp}",
            "decision": "auto_approve_orders",
        },
    )

    verified, detail = proxy.ledger.verify()
    return {
        "run_stamp": stamp,
        "workspace": str(root),
        "steps": steps,
        "pending_approvals": [
            approval.model_dump(mode="json")
            for approval in proxy.queue.list("pending")
        ],
        "blocked": sum(1 for step in steps if step["status"] == OutcomeStatus.BLOCKED.value),
        "pending": sum(
            1 for step in steps if step["status"] == OutcomeStatus.PENDING_APPROVAL.value
        ),
        "ledger": {"verified": verified, "detail": detail, "events": len(proxy.ledger.read())},
    }
