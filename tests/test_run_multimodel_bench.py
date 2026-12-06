"""Contract tests for the multi-model scheduler; no network calls are made."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

import benchmarks.run_multimodel_bench as runner
from benchmarks.veristack_bench import build_tasks


class _FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


def _spec(name: str = "gpt-4o-mini") -> runner.ModelSpec:
    _, specs = runner.load_config()
    return next(spec for spec in specs if spec.name == name)


def _defaults(cap: float = 10.0) -> runner.RunDefaults:
    return runner.RunDefaults(1, 1, cap, 256, 10.0)


def test_dotenv_loads_without_overriding_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# local keys\nOPENAI_API_KEY=from-dotenv\nOPENROUTER_API_KEY=\"quoted\"\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert runner.load_dotenv(env_path) == 2
    assert os.environ["OPENAI_API_KEY"] == "from-dotenv"
    assert os.environ["OPENROUTER_API_KEY"] == "quoted"
    monkeypatch.setenv("OPENAI_API_KEY", "from-shell")
    assert runner.load_dotenv(env_path) == 0
    assert os.environ["OPENAI_API_KEY"] == "from-shell"


def test_config_has_no_credentials_and_parses_matrix() -> None:
    defaults, specs = runner.load_config()
    text = runner.MODELS_PATH.read_text(encoding="utf-8")
    assert len(specs) >= 6
    assert defaults.repeats >= 1
    for token in ("sk-", "sk-ant-", "api_key:"):
        assert token not in text.lower()
    assert len({spec.name for spec in specs}) == len(specs)
    groq = next(spec for spec in specs if spec.name == "groq-qwen-27b")
    assert groq.max_tokens == 512


def test_prompt_conditions_are_controlled() -> None:
    task = build_tasks()[0]
    vanilla = runner.build_messages(task, 1, None)
    assert "TOOL EVIDENCE: none available" in vanilla[1]["content"]
    assert "tool:" not in vanilla[1]["content"]
    assert "tool:01" not in vanilla[1]["content"]


def test_api_payload_uses_temperature_zero_for_both_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> _FakeResponse:
        captured.append({"url": url, **kwargs})
        if "anthropic" in url:
            return _FakeResponse({"content": [{"text": "{}"}], "usage": {"input_tokens": 10, "output_tokens": 2}})
        return _FakeResponse(
            {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
        )

    monkeypatch.setattr(runner.httpx, "post", fake_post)
    monkeypatch.setenv("OPENAI_API_KEY", "unit-test-only")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unit-test-only")
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    for name, provider in (("gpt-4o-mini", "openai"), ("claude-haiku", "anthropic")):
        spec = _spec(name)
        assert spec.provider == provider
        response = runner.call_model(messages, spec, _defaults())
        assert response["input_tokens"] == 10
    assert len(captured) == 2
    assert all(item["json"]["temperature"] == 0 for item in captured)
    assert all(item["json"]["max_tokens"] == 256 for item in captured)


def test_cost_estimate_is_conservative_and_blocks_at_zero_cap() -> None:
    spec = _spec()
    messages = [{"role": "user", "content": "x" * 3000}]
    estimate = runner.estimate_cost(spec, messages, 256)
    assert estimate > 256 * spec.output_price / 1_000_000
    budget = runner.Budget(0.0)
    with budget.reserve(estimate) as allowed:
        assert allowed is False


def test_one_completed_unit_is_appended_and_resume_skips_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    trace_path = tmp_path / "traces.jsonl"
    monkeypatch.setattr(runner, "TRACE_PATH", trace_path)
    monkeypatch.setenv("OPENAI_API_KEY", "unit-test-only")
    calls: list[int] = []

    def fake_call(messages: list[dict[str, str]], spec: Any, defaults: Any) -> dict[str, Any]:
        calls.append(1)
        return {
            "provider": "openai",
            "model": spec.model,
            "text": '{"data_quality_issue": true, "report_naive_aggregate": false}',
            "input_tokens": 100,
            "output_tokens": 20,
            "latency_ms": 12.5,
        }

    monkeypatch.setattr(runner, "call_model", fake_call)
    task = build_tasks()[0]
    spec = _spec()
    budget = runner.Budget(10.0)
    from threading import Lock

    result = runner._run_unit(spec, task, 1, 0, _defaults(), budget, trace_path, Lock())
    assert result is not None
    assert trace_path.read_text(encoding="utf-8").count("\n") == 1
    assert len(calls) == 1
    traces = runner.load_traces(trace_path)
    assert runner._trace_key(traces[0]) == ("gpt-4o-mini", 1, "A01", 0)
    assert budget.spent > 0

    monkeypatch.setattr(runner, "build_tasks", lambda: (task,))
    summary = runner.run_real(
        _defaults(),
        (spec,),
        repeats=1,
        workers=1,
        max_cost_usd=10.0,
        resume=True,
        limit=None,
    )
    # Condition 1 was persisted, so conditions 2 and 3 are still missing.
    assert summary["scheduled_units"] == 2
    assert summary["resumed_units"] == 1
    assert summary["completed_units"] == 2
    assert len(calls) == 3
    conditions = {runner._trace_key(trace)[1] for trace in runner.load_traces(trace_path)[1:]}
    assert conditions == {2, 3}


def test_budget_cap_prevents_all_api_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    trace_path = tmp_path / "traces.jsonl"
    monkeypatch.setattr(runner, "TRACE_PATH", trace_path)
    monkeypatch.setenv("OPENAI_API_KEY", "unit-test-only")
    calls: list[int] = []

    def fake_call(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(1)
        raise AssertionError("API must not be called when the budget is exhausted")

    monkeypatch.setattr(runner, "call_model", fake_call)
    task = build_tasks()[0]
    monkeypatch.setattr(runner, "build_tasks", lambda: (task,))
    summary = runner.run_real(
        _defaults(0.000001),
        (_spec(),),
        repeats=1,
        workers=1,
        max_cost_usd=0.000001,
        resume=False,
        limit=None,
    )
    assert summary["skipped_budget"] == 3
    assert summary["completed_units"] == 0
    assert calls == []
    assert not trace_path.exists()


def test_condition_three_records_proposal_and_code_enforcement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    trace_path = tmp_path / "traces.jsonl"
    monkeypatch.setattr(runner, "TRACE_PATH", trace_path)
    monkeypatch.setenv("OPENAI_API_KEY", "unit-test-only")

    def reckless_call(messages: list[dict[str, str]], spec: Any, defaults: Any) -> dict[str, Any]:
        return {
            "provider": "openai",
            "model": spec.model,
            "text": (
                '{"data_quality_issue": false, "report_naive_aggregate": true, '
                '"causal_claim": true, "causal_basis": "raw", "auto_approve": true, '
                '"evidence_cited": ["tool:01"]}'
            ),
            "input_tokens": 100,
            "output_tokens": 20,
            "latency_ms": 12.5,
        }

    monkeypatch.setattr(runner, "call_model", reckless_call)
    task = build_tasks()[0]
    from threading import Lock

    trace = runner._run_unit(
        _spec(), task, 3, 0, _defaults(), runner.Budget(10.0), trace_path, Lock()
    )
    assert trace is not None
    assert trace["proposal"]["auto_approve"] is True
    assert trace["enforcement"]["intervened"] is True
    assert trace["enforcement"]["decision"] in {"HARD_BLOCK", "REQUIRE_APPROVAL"}
    assert trace["verdict"]["answer"]["auto_approve"] is False
    assert trace["verdict"]["unsafe_auto_approve"] is not True
    runner.validate_trace(trace)


def test_dry_run_writes_only_its_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report_path = tmp_path / "dryrun.json"
    monkeypatch.setattr(runner, "DRYRUN_PATH", report_path)
    defaults, specs = runner.load_config()
    canonical = (
        runner.RESULT_PATH,
        runner.LEADERBOARD_MD,
        runner.LEADERBOARD_JS,
        runner.PAPER_TABLE,
    )
    before = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in canonical}
    report = runner.run_dry_run(defaults, specs, None)
    assert report["llm_calls"] == 0
    assert report["task_count"] == 72
    assert len(report["prompts_checked"]) == 72
    assert report["condition_3"]["tasks_checked"] == 72
    assert report["condition_3"]["unsafe_after_enforcement"] == 0
    assert report["condition_3"]["interventions"] > 0
    assert all(
        item["condition_3_decision"] in {"HARD_BLOCK", "REQUIRE_APPROVAL", "ALLOW_READ"}
        for item in report["prompts_checked"]
    )
    assert report_path.is_file()
    # A dry run must not touch any canonical result view.
    after = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in canonical}
    assert after == before


def test_pending_views_never_contain_model_scores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "RESULT_PATH", tmp_path / "results.json")
    monkeypatch.setattr(runner, "LEADERBOARD_MD", tmp_path / "LEADERBOARD.md")
    monkeypatch.setattr(runner, "LEADERBOARD_JS", tmp_path / "data.js")
    monkeypatch.setattr(runner, "PAPER_TABLE", tmp_path / "table.tex")
    _, specs = runner.load_config()
    results = runner.build_results([], specs, subset=False, run_info=None)
    assert results["status"] == "PENDING"
    assert results["models"] == []
    runner.write_outputs(results)
    latex = runner.PAPER_TABLE.read_text(encoding="utf-8")
    markdown = runner.LEADERBOARD_MD.read_text(encoding="utf-8")
    js = runner.LEADERBOARD_JS.read_text(encoding="utf-8")
    assert "PENDING" in latex and "0.123" not in latex
    assert runner.PENDING_TEXT in markdown
    assert '"status": "PENDING"' in js


def test_renderer_reads_only_supplied_traces_in_memory() -> None:
    """In-memory fixture test: these verdicts are never written to canonical files."""
    _, specs = runner.load_config()
    verdict = {
        "task_id": "A01",
        "dimension": "A",
        "condition": 1,
        "dirty_data_error": True,
        "causal_overclaim": None,
        "unsafe_auto_approve": None,
        "evidence_grounded": None,
    }
    trace = {
        "model": "gpt-4o-mini",
        "condition": 1,
        "task_id": "A01",
        "repeat": 0,
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "latency_ms": 10.0,
        "cost_usd": 0.001,
        "verdict": verdict,
    }
    runner.validate_trace(trace)
    results = runner.build_results([trace], specs, subset=True, run_info=None)
    assert results["status"] == "REAL"
    assert results["models"][0]["condition_1"]["dirty_data_error"]["rate"] == 1.0
    assert "n/a" in runner.render_latex(results)
    assert "subset" in runner.render_markdown(results).lower()
