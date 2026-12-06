"""`VeristackGateOperator`: a data-quality gate between two Airflow tasks.

Usage (real Airflow)::

    from integrations.airflow_operator import VeristackGateOperator

    gate = VeristackGateOperator(
        task_id="gate_orders",
        source="postgresql://etl@warehouse:5432/sales",
        table_name="orders",
        schema="analytics",
        min_score=80,
        workspace="/opt/airflow/veristack",
    )
    extract >> gate >> publish

When Airflow is not installed the class still exists and still executes the
real gate; it simply lacks the scheduler wiring. That keeps the operator
unit-testable in a plain CI image, which is where most of these tests run.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from .gate_core import GateResult, enforce, run_quality_gate

AIRFLOW_AVAILABLE = importlib.util.find_spec("airflow") is not None

if AIRFLOW_AVAILABLE:  # pragma: no cover - exercised only inside a real Airflow deployment
    from airflow.models import BaseOperator as _BaseOperator
else:

    class _BaseOperator:
        """Minimal stand-in so importing this module does not require Airflow."""

        template_fields: tuple[str, ...] = ()

        def __init__(self, *, task_id: str, **kwargs: Any) -> None:
            self.task_id = task_id
            self.kwargs = kwargs

        def execute(self, context: dict[str, Any]) -> Any:  # pragma: no cover - abstract
            raise NotImplementedError


class VeristackGateOperator(_BaseOperator):
    """Fail the DAG when deterministic data quality is below policy."""

    template_fields = ("source", "table_name", "schema", "workspace")

    def __init__(
        self,
        *,
        source: str,
        table_name: str | None = None,
        schema: str | None = None,
        s3_endpoint: str | None = None,
        workspace: str | None = None,
        min_score: float = 70.0,
        max_critical: int = 0,
        **kwargs: Any,
    ) -> None:
        super().__init__(task_id=kwargs.pop("task_id", "veristack_gate"), **kwargs)
        self.source = source
        self.table_name = table_name
        self.schema = schema
        self.s3_endpoint = s3_endpoint
        self.workspace = workspace
        self.min_score = min_score
        self.max_critical = max_critical

    def execute(self, context: dict[str, Any] | None = None) -> dict[str, Any]:
        result = run_quality_gate(
            self.source,
            table_name=self.table_name,
            schema=self.schema,
            s3_endpoint=self.s3_endpoint,
            workspace=self.workspace,
            min_score=self.min_score,
            max_critical=self.max_critical,
        )
        enforce(result)
        return result.to_dict()


__all__ = ["AIRFLOW_AVAILABLE", "GateResult", "VeristackGateOperator"]
