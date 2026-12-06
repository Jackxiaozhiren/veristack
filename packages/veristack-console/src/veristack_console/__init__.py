"""Governance console: a thin, read-mostly control plane over the gateway API."""

from .app import create_app
from .client import GatewayClient, GatewayUnavailable

__version__ = "2.0.0"

__all__ = ["GatewayClient", "GatewayUnavailable", "create_app"]
