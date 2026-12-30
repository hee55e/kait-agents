"""Layer-neutral execution-scoped Connector Profile projection contract."""

from __future__ import annotations


class ConnectorProfileServiceError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(message)


CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY = "connector_profile_execution_snapshot"
CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY = "connector_profile_request_entries"
CONNECTOR_PROFILE_LEGACY_RESOLVER_ID = "connector_profile_v1"
CONNECTOR_PROFILE_RESOLVER_ID = "connector_profile_v2"
CONNECTOR_PROFILE_EFFECTIVE_PREVIEW_SCHEMA_VERSION = 2
CONNECTOR_PROFILE_LEGACY_EXECUTION_SCHEMA_VERSION = 1
CONNECTOR_PROFILE_EXECUTION_SCHEMA_VERSION = 2

CONNECTOR_PROFILE_DOMAIN_BINDINGS: tuple[tuple[str, str], ...] = (
    ("native-admin", "admin"),
    ("native-ai-manager", "ai_manager"),
    ("native-ai-network", "ai_network"),
    ("native-assets", "assets"),
    ("native-browser", "browser"),
    ("native-computer-use", "computer_use"),
    ("native-corpus", "corpus"),
    ("native-fs", "filesystem"),
    ("native-generate", "generate"),
    ("native-plan", "plan"),
    ("native-session", "session"),
    ("native-terminal", "shell"),
    ("native-terminal", "terminal"),
    ("native-tool-manager", "tool_manager"),
    ("native-trigger", "trigger"),
    ("native-world", "world"),
)

CONNECTOR_PROFILE_DOMAIN_REQUEST_KEYS: tuple[str, ...] = tuple(
    f"{domain}_config" for _connector_id, domain in CONNECTOR_PROFILE_DOMAIN_BINDINGS
)
CONNECTOR_PROFILE_DOMAIN_JSON_REQUEST_KEYS: tuple[str, ...] = tuple(
    f"{domain}_config_json" for _connector_id, domain in CONNECTOR_PROFILE_DOMAIN_BINDINGS
)
CONNECTOR_PROFILE_PROJECTION_CONTEXT_KEYS: tuple[str, ...] = (
    "connector_profile_snapshot_hash",
    "connector_profile_resolution",
    "connector_profile_use_site",
    "connector_profile_config_provenance",
    "connector_profile_config_restrictions",
    "connector_profile_config_layers",
    "connector_profile_connection_bindings",
    "connector_profile_ignored_stale_overrides",
)
CONNECTOR_PROFILE_HANDLER_PASSTHROUGH_KEYS: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *CONNECTOR_PROFILE_DOMAIN_REQUEST_KEYS,
            *CONNECTOR_PROFILE_DOMAIN_JSON_REQUEST_KEYS,
            *CONNECTOR_PROFILE_PROJECTION_CONTEXT_KEYS,
        )
    )
)

__all__ = [
    "CONNECTOR_PROFILE_DOMAIN_BINDINGS",
    "CONNECTOR_PROFILE_DOMAIN_JSON_REQUEST_KEYS",
    "CONNECTOR_PROFILE_DOMAIN_REQUEST_KEYS",
    "CONNECTOR_PROFILE_EFFECTIVE_PREVIEW_SCHEMA_VERSION",
    "CONNECTOR_PROFILE_EXECUTION_SCHEMA_VERSION",
    "CONNECTOR_PROFILE_EXECUTION_SNAPSHOT_KEY",
    "CONNECTOR_PROFILE_HANDLER_PASSTHROUGH_KEYS",
    "CONNECTOR_PROFILE_LEGACY_EXECUTION_SCHEMA_VERSION",
    "CONNECTOR_PROFILE_LEGACY_RESOLVER_ID",
    "CONNECTOR_PROFILE_PROJECTION_CONTEXT_KEYS",
    "CONNECTOR_PROFILE_REQUEST_ENTRIES_KEY",
    "CONNECTOR_PROFILE_RESOLVER_ID",
    "ConnectorProfileServiceError",
]
