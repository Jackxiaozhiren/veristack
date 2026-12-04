"""Pipeline contract tests, including negative quality-gate control."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from veristack import analyze, certify_records, scan, verify
from veristack.contracts import CertificationRequest, Decision
from veristack.pipeline import QualityGateRefusal


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "sample.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "value", "group"])
        writer.writerows([[i, i / 2, "A" if i % 2 else "B"] for i in range(1, 51)])
    return path


def test_scan_verify_analyze_chain(tmp_path: Path) -> None:
    source = _source(tmp_path)
    artifact = scan(source, workspace=tmp_path, min_score=0.0)
    verified = verify(artifact)
    assert verified.scan_id == artifact.scan_id
    result = analyze(verified, "Summarize value by group.", run_id="chain-test")
    assert result.graph.quality_scan_id == artifact.scan_id
    assert result.graph.critic_verdict == "pass"


def test_failed_quality_gate_refuses_stage_two(tmp_path: Path) -> None:
    source = _source(tmp_path)
    artifact = scan(source, workspace=tmp_path, min_score=101.0)
    assert artifact.quality_gate_passed is False
    with pytest.raises(QualityGateRefusal):
        verify(artifact)


def test_certify_records_returns_typed_decision() -> None:
    records = [Decision(probs=[0.95, 0.03, 0.02], label=0, u=0.5) for _ in range(120)]
    result = certify_records(records, records, CertificationRequest(beta=0.05))
    assert result.status in {"CERTIFIED", "NOT_CERTIFIABLE"}
    assert 0.0 <= result.automation_rate <= 1.0
    assert 0.0 <= result.error_upper_bound <= 1.0
    assert result.errors >= 0
    assert result.errors <= result.automated
