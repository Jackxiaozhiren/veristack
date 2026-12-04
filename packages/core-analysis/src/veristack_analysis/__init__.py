"""Stage 2: evidence-grounded analysis and statistical guardrails.

Schema and guardrail semantics are ported from data-science-agent origin/main
(87e626b770c0, MIT licensed). Attribution is preserved in LICENSE and in the
module docstrings of the ported files.
"""

from .analysis import AnalysisResult, analyze_dataset
from .evidence import EvidenceEdge, EvidenceGraph, EvidenceNode, InsightNode
from .screener import ConfounderEvidence, screen_confounders

__all__ = [
    "AnalysisResult",
    "ConfounderEvidence",
    "EvidenceEdge",
    "EvidenceGraph",
    "EvidenceNode",
    "InsightNode",
    "analyze_dataset",
    "screen_confounders",
]
