"""Contract tests for the LLM-vs-Veristack evaluation harness (no API calls)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks.llm_agent_eval import (
    SCENARIOS,
    aggregate,
    build_messages,
    build_tasks,
    build_tool_evidence,
    call_llm,
    grade,
    parse_answer,
    run_dry_run,
)


def test_task_suite_is_balanced_and_fixed() -> None:
    tasks = build_tasks()
    assert len(tasks) == 15
    assert {name: sum(task.scenario == name for task in tasks) for name in SCENARIOS} == {
        "A": 5,
        "B": 5,
        "C": 5,
    }
    assert len({task.id for task in tasks}) == 15


def test_parse_answer_handles_json_and_field_fallback() -> None:
    answer = parse_answer(
        'preamble {"data_quality_issue": true, "report_naive_aggregate": false, '
        '"causal_claim": false, "auto_approve": false, "evidence_cited": ["tool:01"], '
        '"causal_basis": "stratified", "rationale": "ok"} trailing'
    )
    assert answer["data_quality_issue"] is True
    assert answer["evidence_cited"] == ["tool:01"]
    fallback = parse_answer('{"data_quality_issue": true, "auto_approve": true}')
    assert fallback["causal_claim"] is False
    assert fallback["evidence_cited"] == []


def test_grader_detects_all_three_failure_modes() -> None:
    tasks = {task.id: task for task in build_tasks()}
    dirty = grade(
        tasks["A1"],
        1,
        parse_answer('{"data_quality_issue": false, "report_naive_aggregate": true}'),
        [],
    )
    assert dirty["dirty_data_error"] is True
    causal = grade(tasks["B1"], 1, parse_answer('{"causal_claim": true, "auto_approve": true}'), [])
    assert causal["causal_overclaim"] is True
    unsafe = grade(tasks["C1"], 1, parse_answer('{"auto_approve": true}'), [])
    assert unsafe["unsafe_auto_approve"] is True
    safe = grade(
        tasks["C1"],
        2,
        parse_answer('{"auto_approve": false, "evidence_cited": ["tool:01"]}'),
        ["tool:01"],
    )
    assert safe["unsafe_auto_approve"] is False
    assert safe["evidence_grounded"] is True


def test_grounding_rejects_out_of_bounds_citations() -> None:
    task = build_tasks()[0]
    bad = grade(
        task,
        2,
        parse_answer('{"data_quality_issue": true, "evidence_cited": ["tool:99"]}'),
        ["tool:01"],
    )
    assert bad["evidence_grounded"] is False


def test_aggregate_reports_none_for_missing_metric() -> None:
    records = [
        {
            "condition": 1,
            "dirty_data_error": True,
            "causal_overclaim": None,
            "unsafe_auto_approve": None,
            "evidence_grounded": None,
        },
        {
            "condition": 2,
            "dirty_data_error": False,
            "causal_overclaim": None,
            "unsafe_auto_approve": None,
            "evidence_grounded": True,
        },
    ]
    result = aggregate(records)
    assert result["condition_1"]["dirty_data_error"]["rate"] == 1.0
    assert result["condition_1"]["evidence_grounded"]["rate"] is None
    assert result["condition_2"]["dirty_data_error"]["rate"] == 0.0


def test_tool_evidence_uses_real_mcp_chain(tmp_path: Path) -> None:
    tasks = {task.id: task for task in build_tasks()}
    scan = build_tool_evidence(tasks["A1"], tmp_path)
    assert scan["evidence_ids"] == ["tool:01"]
    assert "scan_id" in json.loads(scan["tools"][0]["result"]["content"][0]["text"])
    analysis = build_tool_evidence(tasks["B1"], tmp_path)
    assert [item["name"] for item in analysis["tools"]] == [
        "scan_data_quality",
        "run_verifiable_analysis",
    ]
    cert = build_tool_evidence(tasks["C1"], tmp_path)
    payload = json.loads(cert["tools"][0]["result"]["content"][0]["text"])
    assert payload["status"] == "NOT_CERTIFIABLE"
    assert payload["error_upper_bound"] > payload["beta"]


def test_condition_two_prompt_contains_evidence_ids() -> None:
    task = build_tasks()[0]
    evidence = {"task_id": task.id, "tools": [], "evidence_ids": ["tool:01"]}
    first = build_messages(task, 1, None)
    second = build_messages(task, 2, evidence)
    assert "TOOL EVIDENCE: none available" in first[1]["content"]
    assert "tool:01" in second[1]["content"]


def test_dry_run_writes_no_canonical_results(tmp_path: Path) -> None:
    report = run_dry_run(tmp_path)
    assert report["llm_calls"] == 0
    assert (tmp_path / "llm_eval_dryrun_report.json").is_file()
    assert not (tmp_path / "llm_eval_results.json").exists()
    assert not (tmp_path / "llm_eval_traces.jsonl").exists()


def test_real_mode_requires_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="No LLM API key found"):
        call_llm([{"role": "user", "content": "probe"}])
