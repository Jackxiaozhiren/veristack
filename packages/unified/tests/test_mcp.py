"""Unified MCP surface tests with explicit negative controls."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from veristack.mcp import _TOOLS, dispatch, handle_message
from veristack_data import list_issue_ids, propose_repair


def test_tools_list_exposes_exactly_four_tools() -> None:
    response = handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, None)
    assert response is not None
    assert [tool["name"] for tool in response["result"]["tools"]] == [tool["name"] for tool in _TOOLS]
    assert len(_TOOLS) == 4
    assert len({tool["name"] for tool in _TOOLS}) == 4


def test_initialize_and_ping() -> None:
    init = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, None)
    assert init is not None and init["result"]["protocolVersion"] == "2024-11-05"
    assert handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"}, None) is not None
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}, None) is None


def test_unconfirmed_repair_never_writes(tmp_path: Path) -> None:
    result = dispatch(
        "propose_safe_repair",
        {"issue_id": "issue-1", "source_path": str(tmp_path / "data.csv"), "confirm": False},
        tmp_path,
    )
    payload = json.loads(result["content"][0]["text"])
    assert result["isError"] is False
    assert payload["status"] == "PROPOSAL_ONLY"
    assert not (tmp_path / "data.csv").exists()


def test_path_escape_is_refused(tmp_path: Path) -> None:
    result = dispatch("scan_data_quality", {"path": "/etc/passwd"}, tmp_path)
    payload = json.loads(result["content"][0]["text"])
    assert result["isError"] is True
    assert payload["error"] == "PathRefusal"


def test_confirmed_repair_applies_to_copy_without_touching_source(tmp_path: Path) -> None:
    source = tmp_path / "names.csv"
    with source.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "name", "score"])
        for index in range(1, 121):
            writer.writerow([index, [" Alice ", "alice", "BOB", "bob", "N/A"][index % 5], index * 1.5])
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    scan_result = dispatch("scan_data_quality", {"path": str(source)}, tmp_path)
    scan_payload = json.loads(scan_result["content"][0]["text"])
    issue_ids = list_issue_ids(scan_payload["scan_id"], workspace=tmp_path)
    chosen = next(
        issue_id
        for issue_id in issue_ids
        if propose_repair(issue_id, source, workspace=tmp_path) is not None
    )

    repair_result = dispatch(
        "propose_safe_repair",
        {"issue_id": chosen, "source_path": str(source), "confirm": True},
        tmp_path,
    )
    payload = json.loads(repair_result["content"][0]["text"])
    assert repair_result["isError"] is False
    assert payload["status"] == "applied"
    assert payload["rows_changed"] > 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_certify_tool_reads_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        for _ in range(120):
            handle.write(json.dumps({"probs": [0.96, 0.03, 0.01], "label": 0, "u": 0.5}) + "\n")
    result = dispatch(
        "certify_automation_rate",
        {"calibration_path": str(path), "evaluation_path": str(path), "beta": 0.05},
        tmp_path,
    )
    payload = json.loads(result["content"][0]["text"])
    assert result["isError"] is False
    assert payload["status"] in {"CERTIFIED", "NOT_CERTIFIABLE"}
