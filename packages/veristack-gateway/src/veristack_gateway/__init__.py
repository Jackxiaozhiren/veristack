"""Runtime policy gateway for Veristack.

The gateway sits between an AI agent (MCP client) and the downstream data tools.
Every call is resolved against a declarative policy and one of three outcomes is
recorded in an append-only, hash-chained ledger:

* ``ALLOW_READ`` - read-only call that passed its declared gates;
* ``REQUIRE_APPROVAL`` - reversible but state-changing call paused for a human;
* ``HARD_BLOCK`` - refused in code, with a structured reason and remediation.

Layering (enforced by ``scripts/check_dependency_graph.py``): this package may
import the three core packages; it must never import ``veristack`` (the unified
CLI) or ``veristack_console``.
"""

from .approvals import ApprovalQueue
from .engine import PolicyEngine
from .facts import facts_from_tool_result
from .ledger import AuditLedger, LedgerIntegrityError
from .models import (
    ApprovalRequest,
    ApprovalStatus,
    Decision,
    GateFacts,
    GatewayCall,
    GatewayOutcome,
    PolicyEvaluation,
    PolicyEvent,
)
from .policy import GateThresholds, PolicyDocument, Rule
from .proxy import GatewayProxy, ToolBackend, ToolSchemaError
from .server import create_app as create_gateway_app
from .stdio import serve_stdio
from .telemetry import TraceParent, build_telemetry

__version__ = "2.0.0"

__all__ = [
    "ApprovalQueue",
    "ApprovalRequest",
    "ApprovalStatus",
    "AuditLedger",
    "Decision",
    "GateFacts",
    "GateThresholds",
    "GatewayCall",
    "GatewayOutcome",
    "GatewayProxy",
    "LedgerIntegrityError",
    "PolicyDocument",
    "PolicyEngine",
    "PolicyEvaluation",
    "PolicyEvent",
    "Rule",
    "ToolBackend",
    "ToolSchemaError",
    "TraceParent",
    "build_telemetry",
    "create_gateway_app",
    "facts_from_tool_result",
    "serve_stdio",
]
