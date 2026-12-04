"""Open-core boundary: interfaces are abstract and implementations are external."""

from __future__ import annotations

import pytest
from veristack_enterprise import ApprovalWebhook, AuditLogSink, CloudWarehouseConnector


@pytest.mark.parametrize("base", [CloudWarehouseConnector, AuditLogSink, ApprovalWebhook])
def test_enterprise_hooks_cannot_be_instantiated_directly(base: type) -> None:
    with pytest.raises(TypeError):
        base()
