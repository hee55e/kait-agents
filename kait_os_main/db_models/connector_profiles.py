"""Compatibility import for the Connector Profile normalized model family."""

from .connector_profile import (
    AIConnectorConnectionBinding,
    AIConnectorProfileAssignment,
    ConnectorProfile,
    ConnectorProfileRevision,
    ConnectorUseSiteOverride,
)

__all__ = [
    "ConnectorProfile",
    "ConnectorProfileRevision",
    "AIConnectorProfileAssignment",
    "AIConnectorConnectionBinding",
    "ConnectorUseSiteOverride",
]
