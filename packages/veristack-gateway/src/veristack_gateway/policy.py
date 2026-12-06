"""Declarative policy language (``veristack.policy.yaml``).

The language is intentionally small: a rule binds a *tool* and optional *table
globs* to an :class:`~veristack_gateway.models.Action` and exactly one of the
three autonomy levels. Gates are declared per rule, so the quality scanner
itself is never gated by the score it produces.

Precedence (first match wins, most specific first):

1. ``tables.<glob>`` whose optional ``tools`` list contains the tool;
2. ``tools.<name>`` whose ``tables`` glob list matches the request table;
3. ``default``.

An unlisted tool is not silently allowed: the default rule applies, and the
shipped default is ``HARD_BLOCK``.
"""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, model_validator

from .models import Action, Decision, GateName


class GateThresholds(BaseModel):
    """Numeric thresholds shared by every rule that declares a gate."""

    min_quality_score: float = Field(default=70.0, ge=0.0, le=100.0)
    max_critical: int = Field(default=0, ge=0)
    require_confounder_free: bool = True
    require_certified: bool = True
    min_expected_ess_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    max_evidence_age_seconds: int = Field(default=3600, ge=1)


class Rule(BaseModel):
    """One autonomy rule."""

    decision: Decision
    action: Action = Action.WRITE
    gates: tuple[GateName, ...] = ()
    tables: tuple[str, ...] = ("*",)
    tools: tuple[str, ...] = ("*",)
    timeout_ms: int = Field(default=30_000, ge=1)
    note: str = ""

    @model_validator(mode="after")
    def _read_rules_cannot_write(self) -> Rule:
        if self.action is Action.READ and self.decision is Decision.REQUIRE_APPROVAL:
            raise ValueError("REQUIRE_APPROVAL is only meaningful for state-changing actions")
        if self.action is Action.WRITE and self.decision is Decision.ALLOW_READ:
            raise ValueError("ALLOW_READ cannot authorise a write; use REQUIRE_APPROVAL or HARD_BLOCK")
        return self

    def matches_table(self, table: str | None) -> bool:
        if not self.tables or self.tables == ("*",):
            return True
        if table is None:
            return False
        return any(fnmatch(table, pattern) for pattern in self.tables)

    def matches_tool(self, tool: str) -> bool:
        return any(fnmatch(tool, pattern) for pattern in self.tools)


class ApprovalPolicy(BaseModel):
    ttl_seconds: int = Field(default=900, ge=30)
    approvers_required: int = Field(default=1, ge=1, le=5)


class PolicyDocument(BaseModel):
    """Root of ``veristack.policy.yaml``."""

    version: int = 1
    description: str = ""
    gates: GateThresholds = Field(default_factory=GateThresholds)
    approval: ApprovalPolicy = Field(default_factory=ApprovalPolicy)
    default: Rule = Field(
        default_factory=lambda: Rule(
            decision=Decision.HARD_BLOCK,
            action=Action.WRITE,
            gates=(),
            note="fail closed: unlisted tools are refused",
        )
    )
    tools: dict[str, Rule] = Field(default_factory=dict)
    tables: dict[str, Rule] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _version_supported(self) -> PolicyDocument:
        if self.version != 1:
            raise ValueError(f"unsupported policy version: {self.version}")
        return self

    @classmethod
    def load(cls, path: str | Path) -> PolicyDocument:
        payload = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if not isinstance(payload, dict):
            raise ValueError(f"policy root must be a mapping: {path}")
        return cls.model_validate(payload)

    @classmethod
    def packaged(cls) -> PolicyDocument:
        """Packaged reference policy, or the fail-closed empty policy if absent."""
        packaged = Path(__file__).with_name("default_policy.yaml")
        return cls.load(packaged) if packaged.is_file() else cls()

    def dump(self, path: str | Path) -> None:
        Path(path).write_text(
            yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False), encoding="utf-8"
        )

    def resolve(self, tool: str, table: str | None) -> tuple[Rule, str]:
        """Return the winning rule and a stable label for audit."""

        if table is not None:
            for pattern, rule in self.tables.items():
                if fnmatch(table, pattern) and rule.matches_tool(tool):
                    return rule, f"tables.{pattern}"
        for name, rule in self.tools.items():
            if fnmatch(tool, name) and rule.matches_table(table):
                return rule, f"tools.{name}"
        return self.default, "default"

    def declared_tool(self, tool: str) -> bool:
        return any(fnmatch(tool, name) for name in self.tools)

    def redacted(self) -> dict[str, Any]:
        """Policy view safe to serve to the console (no secrets exist here anyway)."""
        return self.model_dump(mode="json")


def load_policy(path: str | Path | None) -> PolicyDocument:
    if path is None:
        return PolicyDocument()
    return PolicyDocument.load(path)
