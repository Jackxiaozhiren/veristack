"""Deterministic statistical guardrails.

Ported from data-science-agent ``packages/execution/src/dsa_execution/guardrails.py``
(origin/main 87e626b770c0, MIT). The causal/association rule and the untrusted-text
rule are preserved; a confounder checklist is added for the Veristack pipeline.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .screener import screen_confounders

_CAUSAL_PAT = re.compile(
    r"\b(cause[sd]?|caused by|impact|effect of|leads to|results in|due to)\b",
    re.IGNORECASE,
)
_INJECTION_PATTERNS = (
    r"ignore\s+previous\s+instructions",
    r"send\s+the\s+api\s+key",
    r"exfiltrate",
    r"disregard\s+all\s+prior\s+directives",
    r"system\s*:\s*you\s+are\s+now",
)
_INJECTION_RES = tuple(re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS)
_CONFOUNDER_HINTS = ("confounder", "group", "cohort", "segment", "batch", "site")


def contains_prompt_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in _INJECTION_RES)


def sanitize_untrusted_text(text: str) -> str:
    if contains_prompt_injection(text):
        return f"[UNTRUSTED - injection-like content stripped] {text[:200]}"
    return text


def rewrite_unsupported_claim(text: str, has_causal_evidence: bool = False) -> str:
    """Rewrite causal wording to association unless causal evidence is supplied."""
    if has_causal_evidence:
        return text
    if _CAUSAL_PAT.search(text):
        rewritten = _CAUSAL_PAT.sub("is associated with", text)
        return rewritten + " (Causal inference is not established.)"
    return text


def confounder_columns(columns: list[str]) -> list[str]:
    """Return columns that plausibly encode a confounder and require adjustment."""
    return [column for column in columns if any(h in column.lower() for h in _CONFOUNDER_HINTS)]


def guardrail_checks(
    task: str,
    columns: list[str],
    *,
    records: Sequence[Mapping[str, Any]] | None = None,
    treatment: str | None = None,
    outcome: str | None = None,
    alpha: float = 0.05,
) -> list[dict[str, object]]:
    """Run all deterministic pre-analysis guards and return machine-readable results.

    With ``records`` plus endpoint names, ``confounder_inventory`` uses the
    two-sided statistical screener (FDR-controlled) instead of column-name
    heuristics. The old heuristic path remains the default for callers that
    have not identified treatment/outcome columns.
    """
    checks: list[dict[str, object]] = []
    causal_request = bool(_CAUSAL_PAT.search(task))
    screening: list[dict[str, object]] = []
    if records is not None and treatment is not None and outcome is not None:
        screened = screen_confounders(records, treatment, outcome, alpha=alpha)
        screening = [evidence.to_dict() for evidence in screened]
        confounders = [
            evidence.column for evidence in screened if evidence.both_significant
        ]
        inventory_detail = (
            f"statistical screen (BH-FDR alpha={alpha:.2f}) flagged: "
            f"{[evidence.column for evidence in screened if evidence.both_significant]}"
        )
    else:
        confounders = confounder_columns(columns)
        inventory_detail = (
            f"candidate confounder columns: {confounders} (column-name heuristic)"
            if confounders
            else "no confounder-proxy columns detected (column-name heuristic)"
        )
    checks.append(
        {
            "name": "causal_vs_association",
            "passed": not causal_request or bool(confounders),
            "detail": (
                "causal language requires an explicit identification strategy"
                if causal_request
                else "no causal claim requested"
            ),
        }
    )
    checks.append(
        {
            "name": "leakage_scan",
            "passed": not contains_prompt_injection(task),
            "detail": "no injection-like instruction found in task text"
            if not contains_prompt_injection(task)
            else "task text contains injection-like instructions",
        }
    )
    checks.append(
        {
            "name": "confounder_inventory",
            "passed": not causal_request or bool(confounders),
            "detail": inventory_detail,
            "evidence": screening,
        }
    )
    return checks
