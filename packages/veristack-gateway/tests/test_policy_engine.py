"""Policy language and evaluation tests, including the fail-closed defaults."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from veristack_gateway import Decision, GateFacts, PolicyDocument, PolicyEngine
from veristack_gateway.models import Action, GateName, ReasonCode, utcnow
from veristack_gateway.policy import GateThresholds, Rule


def _policy(tmp_path: Path, *, min_score: float = 70.0) -> PolicyDocument:
    document = tmp_path / "policy.yaml"
    document.write_text(
        f"""
version: 1
gates:
  min_quality_score: {min_score}
  max_critical: 0
  require_confounder_free: true
  require_certified: true
  min_expected_ess_pct: 10.0
  max_evidence_age_seconds: 3600
default:
  decision: HARD_BLOCK
  action: write
tools:
  scan_data_quality:
    decision: ALLOW_READ
    action: read
    gates: []
  apply_repair:
    decision: REQUIRE_APPROVAL
    action: write
    gates: [quality, certification]
tables:
  "public.billing_*":
    decision: HARD_BLOCK
    action: write
    tools: ["apply_repair"]
    gates: [quality]
""",
        encoding="utf-8",
    )
    return PolicyDocument.load(document)


def test_policy_precedence_table_rule_beats_tool_rule(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    tool_rule, label = policy.resolve("apply_repair", "orders")
    assert (tool_rule.decision, label) == (Decision.REQUIRE_APPROVAL, "tools.apply_repair")
    table_rule, table_label = policy.resolve("apply_repair", "public.billing_2026")
    assert (table_rule.decision, table_label) == (Decision.HARD_BLOCK, "tables.public.billing_*")
    default_rule, default_label = policy.resolve("drop_table", "orders")
    assert (default_rule.decision, default_label) == (Decision.HARD_BLOCK, "default")


def test_write_rule_cannot_be_allow_read() -> None:
    with pytest.raises(ValueError, match="ALLOW_READ cannot authorise a write"):
        Rule(decision=Decision.ALLOW_READ, action=Action.WRITE)


def test_packaged_reference_policy_is_loadable() -> None:
    policy = PolicyDocument.packaged()
    assert policy.gates.min_quality_score == 70.0
    assert "apply_repair" in policy.tools
    rule, _ = policy.resolve("apply_repair", "orders")
    assert rule.gates == (GateName.QUALITY,)


def test_unlisted_tool_is_refused_not_allowed(tmp_path: Path) -> None:
    engine = PolicyEngine(_policy(tmp_path))
    evaluation = engine.evaluate(
        tool="delete_everything", action=Action.WRITE, table=None, facts=None
    )
    assert evaluation.decision is Decision.HARD_BLOCK
    assert evaluation.reason_code is ReasonCode.UNLISTED_TOOL
    assert "Declare an explicit rule" in evaluation.remediation


def test_missing_evidence_fails_closed(tmp_path: Path) -> None:
    engine = PolicyEngine(_policy(tmp_path))
    evaluation = engine.evaluate(
        tool="apply_repair", action=Action.WRITE, table=None, facts=None
    )
    assert evaluation.decision is Decision.HARD_BLOCK
    assert evaluation.reason_code is ReasonCode.MISSING_EVIDENCE
    assert [gate.passed for gate in evaluation.gates] == [False, False]


def test_quality_gate_blocks_low_scores_and_critical_issues(tmp_path: Path) -> None:
    engine = PolicyEngine(_policy(tmp_path))
    now = utcnow()
    low = GateFacts(quality_score=42.0, critical_issues=0, certification_status="CERTIFIED", captured_at=now)
    evaluation = engine.evaluate(tool="apply_repair", action=Action.WRITE, table=None, facts=low)
    assert evaluation.decision is Decision.HARD_BLOCK
    assert evaluation.reason_code is ReasonCode.QUALITY_BELOW_THRESHOLD
    assert "Repair the data" in evaluation.remediation

    critical = GateFacts(quality_score=99.0, critical_issues=2, certification_status="CERTIFIED", captured_at=now)
    blocked = engine.evaluate(tool="apply_repair", action=Action.WRITE, table=None, facts=critical)
    assert blocked.reason_code is ReasonCode.CRITICAL_ISSUES


def test_gate_order_reports_the_first_failure(tmp_path: Path) -> None:
    engine = PolicyEngine(_policy(tmp_path))
    facts = GateFacts(
        quality_score=91.0,
        critical_issues=0,
        certification_status="NOT_CERTIFIABLE",
        captured_at=utcnow(),
    )
    evaluation = engine.evaluate(tool="apply_repair", action=Action.WRITE, table=None, facts=facts)
    assert evaluation.decision is Decision.HARD_BLOCK
    assert evaluation.reason_code is ReasonCode.NOT_CERTIFIABLE
    assert [gate.gate for gate in evaluation.gates] == [GateName.QUALITY, GateName.CERTIFICATION]
    assert evaluation.gates[0].passed and not evaluation.gates[1].passed


def test_stale_evidence_is_refused(tmp_path: Path) -> None:
    engine = PolicyEngine(_policy(tmp_path))
    old = GateFacts(
        quality_score=99.0,
        critical_issues=0,
        certification_status="CERTIFIED",
        captured_at=utcnow() - timedelta(seconds=7200),
    )
    evaluation = engine.evaluate(tool="apply_repair", action=Action.WRITE, table=None, facts=old)
    assert evaluation.reason_code is ReasonCode.STALE_EVIDENCE


def test_all_gates_pass_requires_approval(tmp_path: Path) -> None:
    engine = PolicyEngine(_policy(tmp_path))
    facts = GateFacts(
        quality_score=88.0, critical_issues=0, certification_status="CERTIFIED", captured_at=utcnow()
    )
    evaluation = engine.evaluate(tool="apply_repair", action=Action.WRITE, table=None, facts=facts)
    assert evaluation.decision is Decision.REQUIRE_APPROVAL
    assert evaluation.reason_code is ReasonCode.APPROVAL_REQUIRED
    assert all(gate.passed for gate in evaluation.gates)


def test_confounding_and_ess_gates(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    policy.tools["publish_decision"] = Rule(
        decision=Decision.REQUIRE_APPROVAL,
        action=Action.WRITE,
        gates=(GateName.CONFOUNDING, GateName.EXPECTED_ESS),
    )
    engine = PolicyEngine(policy)
    confounded = GateFacts(
        confounding_detected=True, expected_ess_pct=40.0, captured_at=utcnow()
    )
    assert (
        engine.evaluate(
            tool="publish_decision", action=Action.WRITE, table=None, facts=confounded
        ).reason_code
        is ReasonCode.CONFOUNDING_DETECTED
    )
    low_ess = GateFacts(confounding_detected=False, expected_ess_pct=3.0, captured_at=utcnow())
    assert (
        engine.evaluate(
            tool="publish_decision", action=Action.WRITE, table=None, facts=low_ess
        ).reason_code
        is ReasonCode.ESS_BELOW_THRESHOLD
    )
    clean = GateFacts(confounding_detected=False, expected_ess_pct=61.0, captured_at=utcnow())
    assert (
        engine.evaluate(
            tool="publish_decision", action=Action.WRITE, table=None, facts=clean
        ).decision
        is Decision.REQUIRE_APPROVAL
    )


def test_thresholds_are_validated() -> None:
    with pytest.raises(ValueError):
        GateThresholds(min_quality_score=120.0)
    with pytest.raises(ValueError, match="unsupported policy version"):
        PolicyDocument(version=2)
