"""Contract tests for the pinned DataSentry stage-1 adapter."""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path

from veristack_data import apply_repair, list_issue_ids, propose_repair, scan_dataset


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_scan_dataset_detects_issues_without_mutating_source(tmp_path: Path) -> None:
    source = tmp_path / "dirty.csv"
    with source.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "value", "group"])
        for index in range(1, 41):
            writer.writerow([index, "" if index % 11 == 0 else index * 1.5, "A" if index % 2 else "B"])
    before = _digest(source)

    summary = scan_dataset(source, workspace=tmp_path)

    assert summary.scan_id
    assert summary.dataset_id == "dirty"
    assert 0.0 <= summary.overall <= 100.0
    assert summary.detector_count >= 1
    assert summary.issue_count >= 1
    assert _digest(source) == before


def test_repair_applies_to_copy_and_never_overwrites_source(tmp_path: Path) -> None:
    source = tmp_path / "names.csv"
    with source.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "name", "score"])
        for index in range(1, 121):
            name = [" Alice ", "alice", "BOB", "bob", "N/A", "unknown"][index % 6]
            writer.writerow([index, name, index * 1.5])
    before = _digest(source)

    summary = scan_dataset(source, workspace=tmp_path)
    result = None
    for issue_id in list_issue_ids(summary.scan_id, workspace=tmp_path):
        proposal = propose_repair(issue_id, source, workspace=tmp_path)
        if proposal is not None:
            result = apply_repair(issue_id, source, workspace=tmp_path)
            assert proposal["operation"]
            break

    assert result is not None
    assert result["status"] == "applied"
    assert result["rows_changed"] > 0
    assert _digest(source) == before
    assert any(path.suffix == ".csv" and path != source for path in tmp_path.rglob("*.csv"))
