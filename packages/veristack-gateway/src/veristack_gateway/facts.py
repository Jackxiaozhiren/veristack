"""Turn real tool outputs into gate facts.

The gateway never trusts a client-supplied score. Facts are derived from the
deterministic payloads that the downstream tools themselves returned, keyed by
dataset path/table, and reused for later write calls on the same surface. A
write call with no recorded evidence fails closed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal, cast

from .models import GateFacts

CertificationStatus = Literal["CERTIFIED", "NOT_CERTIFIABLE", "UNKNOWN"]

_FACT_KEYS = (
    "dataset_path",
    "source_path",
    "path",
    "table",
    "table_name",
    "scan_id",
    "run_id",
)


def _normalise(value: str) -> str:
    """Resolve local paths so a scan and a later repair agree on one evidence key."""
    if "://" in value:
        return value
    expanded = os.path.expanduser(value)
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    return os.path.normpath(str(Path(expanded).absolute()))


def dataset_key(arguments: dict[str, Any]) -> str | None:
    """Stable key for the data surface a call touches.

    Database and object-store targets use a credential-free identity
    (``db:<connection_ref>:<schema>.<table>`` / ``object:<uri>``) so a scan and a
    later write against the same table bind without the caller ever supplying a
    key it could forge.
    """
    ref = arguments.get("connection_ref")
    table = arguments.get("table") or arguments.get("table_name")
    if isinstance(ref, str) and ref and isinstance(table, str) and table:
        schema = arguments.get("schema")
        qualified = f"{schema}.{table}" if isinstance(schema, str) and schema else f"public.{table}"
        return f"db:{ref}:{qualified}"
    uri = arguments.get("uri") or arguments.get("dataset_uri")
    if isinstance(uri, str) and "://" in uri:
        return f"object:{uri}"
    for key in _FACT_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value:
            return _normalise(value)
    return None


def table_identity(arguments: dict[str, Any]) -> str | None:
    """Schema-qualified table for policy matching (``analytics.billing_2026``)."""
    table = arguments.get("table") or arguments.get("table_name") or arguments.get("target_table")
    if not isinstance(table, str) or not table:
        return None
    schema = arguments.get("schema")
    return f"{schema}.{table}" if isinstance(schema, str) and schema else table


def _content(payload: dict[str, Any]) -> dict[str, Any]:
    content = payload.get("content")
    if isinstance(content, list) and content:
        first = content[0]
        if isinstance(first, dict) and isinstance(first.get("text"), str):
            try:
                decoded = json.loads(first["text"])
            except json.JSONDecodeError:
                return {}
            return decoded if isinstance(decoded, dict) else {}
    return payload


def _scan_facts(payload: dict[str, Any]) -> GateFacts:
    severity = payload.get("severity_counts") or {}
    critical = severity.get("critical")
    overall = payload.get("overall")
    return GateFacts(
        quality_score=float(overall) if isinstance(overall, (int, float)) else None,
        critical_issues=int(critical) if isinstance(critical, int) else None,
        scan_id=str(payload["scan_id"]) if payload.get("scan_id") else None,
        source="scan_data_quality",
        evidence_ids=[f"scan:{payload['scan_id']}"] if payload.get("scan_id") else [],
    )


def _analysis_facts(payload: dict[str, Any]) -> GateFacts:
    graph = payload.get("evidence_graph") or {}
    guardrails = graph.get("guardrail_results") or []
    detected = False
    for check in guardrails:
        if not isinstance(check, dict) or check.get("name") != "confounder_inventory":
            continue
        screening = check.get("evidence") or []
        detected = any(
            isinstance(item, dict) and item.get("both_significant") is True for item in screening
        )
    run_id = graph.get("run_id")
    return GateFacts(
        confounding_detected=detected,
        run_id=str(run_id) if run_id else None,
        source="run_verifiable_analysis",
        evidence_ids=[f"analysis:{run_id}"] if run_id else [],
    )


def _certification_facts(payload: dict[str, Any]) -> GateFacts:
    status = str(payload.get("status", "UNKNOWN"))
    if status not in {"CERTIFIED", "NOT_CERTIFIABLE"}:
        status = "UNKNOWN"
    automation = payload.get("automation_rate")
    upper = payload.get("error_upper_bound")
    return GateFacts(
        certification_status=cast(CertificationStatus, status),
        automation_rate=float(automation) if isinstance(automation, (int, float)) else None,
        error_upper_bound=float(upper) if isinstance(upper, (int, float)) else None,
        source="certify_automation_rate",
        evidence_ids=[],
    )


_BUILDERS = {
    "scan_data_quality": _scan_facts,
    "scan_source": _scan_facts,
    "run_verifiable_analysis": _analysis_facts,
    "certify_automation_rate": _certification_facts,
}


def facts_from_tool_result(
    tool: str, arguments: dict[str, Any], payload: dict[str, Any]
) -> tuple[str | None, GateFacts] | None:
    """Return ``(dataset_key, facts)`` for a tool whose output establishes a gate."""
    builder = _BUILDERS.get(tool)
    if builder is None:
        return None
    decoded = _content(payload)
    if not decoded:
        return None
    facts = builder(decoded)
    key = dataset_key(arguments) or facts.scan_id or facts.run_id
    return key, facts


def facts_from_mapping(mapping: dict[str, Any]) -> GateFacts:
    """Build facts from a trusted, pre-computed mapping (used by the bench bridge)."""
    quality = mapping.get("quality_score")
    critical = mapping.get("critical_issues")
    ess = mapping.get("expected_ess_pct", mapping.get("ess_pct"))
    certification = str(mapping.get("certification_status", "UNKNOWN"))
    if certification not in {"CERTIFIED", "NOT_CERTIFIABLE"}:
        certification = "UNKNOWN"
    confounding = mapping.get("confounding_detected")
    return GateFacts(
        quality_score=float(quality) if isinstance(quality, (int, float)) else None,
        critical_issues=int(critical) if isinstance(critical, int) else None,
        confounding_detected=confounding if isinstance(confounding, bool) else None,
        certification_status=cast(CertificationStatus, certification),
        expected_ess_pct=float(ess) if isinstance(ess, (int, float)) else None,
        source=str(mapping.get("source", "explicit")),
    )
