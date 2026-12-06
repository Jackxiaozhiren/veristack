"""Deterministic policy evaluation.

The engine is pure: it takes a resolved rule plus a :class:`GateFacts` snapshot
and returns a decision with machine-readable reasons. All I/O (evidence lookup,
downstream execution, ledger) lives in :mod:`veristack_gateway.proxy`, so this
module is exhaustively testable without a database or a network.
"""

from __future__ import annotations

from datetime import datetime

from .models import (
    Action,
    Decision,
    GateCheck,
    GateFacts,
    GateName,
    PolicyEvaluation,
    ReasonCode,
    utcnow,
)
from .policy import PolicyDocument, Rule

_REMEDIATION = {
    ReasonCode.UNLISTED_TOOL: (
        "Declare an explicit rule for this tool in veristack.policy.yaml; unlisted "
        "tools are refused by design."
    ),
    ReasonCode.MISSING_EVIDENCE: (
        "Run scan_data_quality (and run_verifiable_analysis / certify_automation_rate "
        "when the rule requires them) so the gateway can evaluate the gate."
    ),
    ReasonCode.STALE_EVIDENCE: (
        "Re-scan the data: the recorded evidence is older than the policy's "
        "max_evidence_age_seconds."
    ),
    ReasonCode.QUALITY_BELOW_THRESHOLD: (
        "Repair the data (propose_safe_repair on a copy) and re-scan until the "
        "quality score clears min_quality_score."
    ),
    ReasonCode.CRITICAL_ISSUES: (
        "Resolve critical findings first; max_critical is a hard ceiling, not a warning."
    ),
    ReasonCode.CONFOUNDING_DETECTED: (
        "Adjust for the screened confounders (or drop the causal claim) and re-run "
        "run_verifiable_analysis with treatment/outcome set."
    ),
    ReasonCode.NOT_CERTIFIABLE: (
        "The conformal gate refused. Widen calibration data, lower beta, or keep the "
        "decision under human review instead of automating it."
    ),
    ReasonCode.ESS_BELOW_THRESHOLD: (
        "The effective sample size is too small for a defensible automated decision; "
        "collect more calibration data or escalate to a human."
    ),
    ReasonCode.APPROVAL_REQUIRED: (
        "A human must approve this call. Approve it in the governance console; the "
        "gateway executes it exactly once with the approved idempotency key."
    ),
    ReasonCode.APPROVAL_EXPIRED: "Request a fresh approval; expired requests never execute.",
    ReasonCode.APPROVAL_REJECTED: "The request was rejected by a reviewer; nothing was executed.",
    ReasonCode.ALREADY_EXECUTED: "This idempotency key already executed; the cached result is returned.",
    ReasonCode.TOOL_TIMEOUT: "The downstream tool exceeded the rule's timeout_ms; retry or raise it.",
    ReasonCode.TOOL_FAILED: "The downstream tool raised; inspect the error and retry with --resume semantics.",
}


class PolicyEngine:
    def __init__(self, policy: PolicyDocument) -> None:
        self.policy = policy

    def evaluate(
        self,
        *,
        tool: str,
        action: Action,
        table: str | None,
        facts: GateFacts | None,
        now: datetime | None = None,
    ) -> PolicyEvaluation:
        rule, label = self.policy.resolve(tool, table)
        moment = now or utcnow()
        checks: list[GateCheck] = []
        failure: ReasonCode | None = None

        if not self.policy.declared_tool(tool) and label == "default":
            return self._result(
                rule=rule,
                label=label,
                tool=tool,
                action=action,
                table=table,
                facts=facts,
                decision=Decision.HARD_BLOCK,
                reason_code=ReasonCode.UNLISTED_TOOL,
                checks=checks,
                reason=f"tool {tool!r} has no explicit policy rule",
            )

        for gate in rule.gates:
            check, code = self._check_gate(gate, facts, rule, now=moment)
            checks.append(check)
            if not check.passed and failure is None:
                failure = code

        if failure is not None:
            return self._result(
                rule=rule,
                label=label,
                tool=tool,
                action=action,
                table=table,
                facts=facts,
                decision=Decision.HARD_BLOCK,
                reason_code=failure,
                checks=checks,
                reason=self._failure_text(failure, facts, rule),
            )

        reason_code = (
            ReasonCode.APPROVAL_REQUIRED
            if rule.decision is Decision.REQUIRE_APPROVAL
            else ReasonCode.ALLOWED
        )
        return self._result(
            rule=rule,
            label=label,
            tool=tool,
            action=action,
            table=table,
            facts=facts,
            decision=rule.decision,
            reason_code=reason_code,
            checks=checks,
            reason=(
                "all declared gates passed"
                if rule.decision is Decision.ALLOW_READ
                else "all gates passed; a human approval is required before execution"
            ),
        )

    # -- gates -----------------------------------------------------------

    def _check_gate(
        self,
        gate: GateName,
        facts: GateFacts | None,
        rule: Rule,
        *,
        now: datetime,
    ) -> tuple[GateCheck, ReasonCode]:
        thresholds = self.policy.gates
        if facts is None:
            return (
                GateCheck(
                    gate=gate,
                    passed=False,
                    detail="no evidence recorded for this data surface",
                ),
                ReasonCode.MISSING_EVIDENCE,
            )
        age = (now - facts.captured_at).total_seconds()
        if age > thresholds.max_evidence_age_seconds:
            return (
                GateCheck(
                    gate=gate,
                    passed=False,
                    detail=(
                        f"evidence captured {age:.0f}s ago exceeds "
                        f"max_evidence_age_seconds={thresholds.max_evidence_age_seconds}"
                    ),
                ),
                ReasonCode.STALE_EVIDENCE,
            )

        if gate is GateName.QUALITY:
            if facts.quality_score is None:
                return (
                    GateCheck(gate=gate, passed=False, detail="quality score not established"),
                    ReasonCode.MISSING_EVIDENCE,
                )
            if facts.quality_score < thresholds.min_quality_score:
                return (
                    GateCheck(
                        gate=gate,
                        passed=False,
                        detail=(
                            f"quality score {facts.quality_score:.2f} < "
                            f"min_quality_score={thresholds.min_quality_score:.2f}"
                        ),
                    ),
                    ReasonCode.QUALITY_BELOW_THRESHOLD,
                )
            if facts.critical_issues is not None and facts.critical_issues > thresholds.max_critical:
                return (
                    GateCheck(
                        gate=gate,
                        passed=False,
                        detail=(
                            f"{facts.critical_issues} critical issues > "
                            f"max_critical={thresholds.max_critical}"
                        ),
                    ),
                    ReasonCode.CRITICAL_ISSUES,
                )
            return (
                GateCheck(
                    gate=gate,
                    passed=True,
                    detail=(
                        f"quality score {facts.quality_score:.2f} >= "
                        f"{thresholds.min_quality_score:.2f}, critical issues "
                        f"{facts.critical_issues if facts.critical_issues is not None else 'n/a'}"
                    ),
                ),
                ReasonCode.ALLOWED,
            )

        if gate is GateName.CONFOUNDING:
            if facts.confounding_detected is None:
                return (
                    GateCheck(gate=gate, passed=False, detail="confounder screen not run"),
                    ReasonCode.MISSING_EVIDENCE,
                )
            if facts.confounding_detected and thresholds.require_confounder_free:
                return (
                    GateCheck(
                        gate=gate,
                        passed=False,
                        detail="BH-FDR screen flagged a column associated with both treatment and outcome",
                    ),
                    ReasonCode.CONFOUNDING_DETECTED,
                )
            return (
                GateCheck(
                    gate=gate,
                    passed=True,
                    detail="no uncontrolled confounder flagged by the screen",
                ),
                ReasonCode.ALLOWED,
            )

        if gate is GateName.CERTIFICATION:
            if facts.certification_status == "UNKNOWN":
                return (
                    GateCheck(gate=gate, passed=False, detail="no certification record"),
                    ReasonCode.MISSING_EVIDENCE,
                )
            if facts.certification_status == "NOT_CERTIFIABLE" and thresholds.require_certified:
                return (
                    GateCheck(
                        gate=gate,
                        passed=False,
                        detail=(
                            "conformal gate returned NOT_CERTIFIABLE "
                            f"(upper bound {facts.error_upper_bound})"
                        ),
                    ),
                    ReasonCode.NOT_CERTIFIABLE,
                )
            return (
                GateCheck(
                    gate=gate,
                    passed=True,
                    detail=f"certification status {facts.certification_status}",
                ),
                ReasonCode.ALLOWED,
            )

        if facts.expected_ess_pct is None:
            return (
                GateCheck(gate=gate, passed=False, detail="effective sample size not established"),
                ReasonCode.MISSING_EVIDENCE,
            )
        if facts.expected_ess_pct < thresholds.min_expected_ess_pct:
            return (
                GateCheck(
                    gate=gate,
                    passed=False,
                    detail=(
                        f"ESS {facts.expected_ess_pct:.1f}% < "
                        f"min_expected_ess_pct={thresholds.min_expected_ess_pct:.1f}%"
                    ),
                ),
                ReasonCode.ESS_BELOW_THRESHOLD,
            )
        return (
            GateCheck(
                gate=gate,
                passed=True,
                detail=f"ESS {facts.expected_ess_pct:.1f}% clears the floor",
            ),
            ReasonCode.ALLOWED,
        )

    @staticmethod
    def _failure_text(code: ReasonCode, facts: GateFacts | None, rule: Rule) -> str:
        head = {
            ReasonCode.MISSING_EVIDENCE: "gate evidence is missing",
            ReasonCode.STALE_EVIDENCE: "gate evidence is stale",
            ReasonCode.QUALITY_BELOW_THRESHOLD: "data quality is below the policy threshold",
            ReasonCode.CRITICAL_ISSUES: "unresolved critical data issues",
            ReasonCode.CONFOUNDING_DETECTED: "an uncontrolled confounder was detected",
            ReasonCode.NOT_CERTIFIABLE: "the conformal gate refused to certify",
            ReasonCode.ESS_BELOW_THRESHOLD: "the effective sample size is below the policy floor",
        }.get(code, "policy gate refused")
        suffix = f" (rule note: {rule.note})" if rule.note else ""
        score = f"; recorded quality={facts.quality_score}" if facts and facts.quality_score else ""
        return f"{head}{score}{suffix}"

    def _result(
        self,
        *,
        rule: Rule,
        label: str,
        tool: str,
        action: Action,
        table: str | None,
        facts: GateFacts | None,
        decision: Decision,
        reason_code: ReasonCode,
        checks: list[GateCheck],
        reason: str,
    ) -> PolicyEvaluation:
        return PolicyEvaluation(
            decision=decision,
            reason_code=reason_code,
            reason=reason,
            remediation=_REMEDIATION.get(reason_code, ""),
            action=action,
            tool=tool,
            table=table,
            matched_rule=label,
            gates=checks,
            facts=facts,
        )
