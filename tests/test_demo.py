"""End-to-end demo contract: reproducible artifacts and a real certification."""

from __future__ import annotations

import json
from pathlib import Path

from veristack.demo import run_demo


def test_demo_is_reproducible_and_writes_all_artifacts(tmp_path: Path) -> None:
    first = run_demo(tmp_path / "run1")
    second = run_demo(tmp_path / "run2")

    assert first.scan.dataset_sha256 == second.scan.dataset_sha256
    assert first.certification.status == "CERTIFIED"
    assert second.certification.status == "CERTIFIED"
    assert first.critic_verdict == "pass"
    for name in ("scan.json", "evidence_graph.json", "report.md", "certification.json", "reproduce.sh", "index.html"):
        assert (tmp_path / "run1" / name).is_file()

    certification = json.loads((tmp_path / "run1" / "certification.json").read_text(encoding="utf-8"))
    assert certification["error_upper_bound"] <= certification["beta"]
