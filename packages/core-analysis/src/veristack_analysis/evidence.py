"""Evidence graph schema, ported from data-science-agent (MIT, origin/main 87e626b).

Timestamps are intentionally omitted so an identical input produces a byte-identical
artifact, which is a requirement of the Veristack reproducibility contract.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class EvidenceNode(BaseModel):
    id: str
    claim: str
    source_type: Literal["sql", "python", "statistical_test", "model", "visualization"]
    source_id: str
    result: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(ge=0.0, le=1.0, default=1.0)
    validation_status: Literal["pending", "verified", "failed"] = "verified"


class InsightNode(BaseModel):
    id: str
    finding: str
    evidence_ids: list[str] = Field(default_factory=list)
    magnitude: str | None = None
    limitation: str | None = None


class EvidenceEdge(BaseModel):
    from_id: str
    to_id: str
    kind: Literal["supports", "derives_from", "validates"] = "supports"


class EvidenceGraph(BaseModel):
    run_id: str
    dataset_id: str
    dataset_path: str | None = None
    dataset_sha256: str | None = None
    quality_scan_id: str | None = None
    nodes: list[EvidenceNode] = Field(default_factory=list)
    insights: list[InsightNode] = Field(default_factory=list)
    edges: list[EvidenceEdge] = Field(default_factory=list)
    guardrail_results: list[dict[str, Any]] = Field(default_factory=list)
    critic_verdict: Literal["pass", "revise", "fail"] = "revise"
    task: str = ""

    def trace_insight(self, insight_id: str) -> dict[str, Any]:
        insight = next((item for item in self.insights if item.id == insight_id), None)
        if insight is None:
            return {"error": f"insight not found: {insight_id}"}
        evidence = [node for node in self.nodes if node.id in insight.evidence_ids]
        return {
            "insight": insight.model_dump(mode="json"),
            "evidence": [node.model_dump(mode="json") for node in evidence],
            "dataset": {
                "dataset_id": self.dataset_id,
                "path": self.dataset_path,
                "sha256": self.dataset_sha256,
            },
        }
