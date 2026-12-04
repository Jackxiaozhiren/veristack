"""Abstract base classes for the commercial extension boundary.

These interfaces are deliberately side-effect free. The open-source engine never
imports an implementation, and an implementation may not weaken the three-stage
quality, evidence and certification gates.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class CloudWarehouseConnector(ABC):
    """Read-only connector for enterprise warehouses (Snowflake, BigQuery, Databricks)."""

    @abstractmethod
    def describe(self) -> dict[str, Any]:
        """Return a redacted description of the connection; never a DSN or credential."""

    @abstractmethod
    def read_table(self, table: str, limit: int = 1000) -> list[dict[str, Any]]:
        """Read rows through the same quality contract as local connectors."""


class AuditLogSink(ABC):
    """Append-only, tamper-evident audit sink for gated decisions."""

    @abstractmethod
    def append(self, event: dict[str, Any]) -> str:
        """Append one redacted event and return its immutable event id."""

    @abstractmethod
    def verify_chain(self) -> bool:
        """Verify that no previously appended event was altered or removed."""


class ApprovalWebhook(ABC):
    """Multi-level human approval hook for state-changing actions."""

    @abstractmethod
    def request(self, action: str, payload: dict[str, Any]) -> str:
        """Request approval and return a correlation id."""

    @abstractmethod
    def status(self, correlation_id: str) -> str:
        """Return pending, approved or rejected. Never treat timeout as approval."""
