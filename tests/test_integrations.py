"""Airflow operator and dbt sidecar integration tests (no Airflow/dbt required)."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from integrations.airflow_operator import AIRFLOW_AVAILABLE, VeristackGateOperator
from integrations.dbt_post_hook.run_gate import ManifestError, main, resolve_model_relation
from integrations.gate_core import GateFailure, enforce, run_quality_gate


def _clean_csv(path: Path, rows: int = 240) -> Path:
    rng = random.Random(7)
    header = "order_id,amount,region\n"
    body = "".join(
        f"{index},{round(rng.uniform(10.0, 400.0), 2)},{rng.choice(('A', 'B'))}\n"
        for index in range(1, rows + 1)
    )
    path.write_text(header + body, encoding="utf-8")
    return path


def _dirty_csv(path: Path, rows: int = 400) -> Path:
    header = "order_id,amount,region\n"
    body = "".join("1,=cmd|' /C calc'!A0,\n" for _ in range(rows))
    path.write_text(header + body, encoding="utf-8")
    return path


def test_gate_passes_clean_data_and_fails_dirty_data(tmp_path: Path) -> None:
    clean = _clean_csv(tmp_path / "clean.csv")
    passed = run_quality_gate(clean, workspace=tmp_path, min_score=70.0)
    assert passed.passed is True
    assert passed.overall >= 70.0
    assert enforce(passed) is passed
    assert passed.to_dict()["scan_id"]

    dirty = _dirty_csv(tmp_path / "dirty.csv")
    failed = run_quality_gate(dirty, workspace=tmp_path, min_score=70.0)
    assert failed.passed is False
    assert "quality score" in failed.reason
    with pytest.raises(GateFailure) as excinfo:
        enforce(failed)
    assert excinfo.value.result.passed is False
    assert excinfo.value.result.overall < 70.0


def test_airflow_operator_executes_the_real_gate(tmp_path: Path) -> None:
    clean = _clean_csv(tmp_path / "clean.csv")
    operator = VeristackGateOperator(
        task_id="gate_clean",
        source=str(clean),
        workspace=str(tmp_path),
        min_score=70.0,
    )
    assert operator.task_id == "gate_clean"
    result = operator.execute({})
    assert result["passed"] is True
    assert set(operator.template_fields) == {"source", "table_name", "schema", "workspace"}

    dirty = _dirty_csv(tmp_path / "dirty.csv")
    failing = VeristackGateOperator(task_id="gate_dirty", source=str(dirty), workspace=str(tmp_path))
    with pytest.raises(GateFailure, match="quality score"):
        failing.execute({})

    # The operator must be importable and usable in a plain CI image.
    assert isinstance(AIRFLOW_AVAILABLE, bool)


def test_manifest_relation_resolution() -> None:
    manifest = {
        "nodes": {
            "model.sales.orders": {
                "resource_type": "model",
                "name": "orders",
                "alias": "orders_v2",
                "database": "analytics",
                "schema": "marts",
            },
            "test.sales.orders_unique": {"resource_type": "test", "name": "orders_unique"},
        }
    }
    relation = resolve_model_relation(manifest, "orders")
    assert relation == {"database": "analytics", "schema": "marts", "alias": "orders_v2"}
    with pytest.raises(ManifestError, match="not found"):
        resolve_model_relation(manifest, "missing")
    with pytest.raises(ManifestError, match="no nodes"):
        resolve_model_relation({"nodes": {}}, "orders")


def test_manifest_rejects_ambiguous_names() -> None:
    manifest = {
        "nodes": {
            "model.a.orders": {"resource_type": "model", "name": "orders", "schema": "a", "alias": "orders"},
            "model.b.orders": {"resource_type": "model", "name": "orders", "schema": "b", "alias": "orders"},
        }
    }
    with pytest.raises(ManifestError, match="ambiguous"):
        resolve_model_relation(manifest, "orders")


def test_dbt_gate_cli_dry_run_and_bad_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "nodes": {
                    "model.sales.orders": {
                        "resource_type": "model",
                        "name": "orders",
                        "schema": "marts",
                        "alias": "orders",
                        "database": "analytics",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    assert main(["--manifest", str(manifest), "--model", "orders", "--source", "postgresql://x/y", "--dry-run"]) == 0
    assert main(["--manifest", str(tmp_path / "missing.json"), "--model", "orders", "--source", "x"]) == 2
    assert main(["--manifest", str(manifest), "--model", "nope", "--source", "postgresql://x/y"]) == 2
