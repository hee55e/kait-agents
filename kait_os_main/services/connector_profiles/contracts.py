"""Connector Profile validation and restrictive sparse-composition contracts.

This module owns only secret-free reusable connector configuration. Existing
connector-family parsers remain the final typed validators; credentials,
ConnectorInstance state, tool binding, and HITL authority stay elsewhere.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any

from kait_os_main.contracts.computer_use.actions import COMPUTER_USE_APP_TIERS
from kait_os_main.contracts.computer_use.categories import CATEGORY_TIER_FIELDS
from kait_os_main.core.common.canonical_json import CanonicalJsonError, canonical_digest
from kait_os_main.core.common.content_digest import digest_hex
from kait_os_main.core.common.secret_classifier import KeyClass, PathToken, classify_key, sanitize_url, scan_value
from kait_os_main.core.interfaces.filesystem import FileSystemConfig
from kait_os_main.services.system.config_provider import (
    AdminConnectorConfig,
    AIManagerConnectorConfig,
    AINetworkConnectorConfig,
    AssetsConnectorConfig,
    BrowserConnectorConfig,
    ComputerUseConnectorConfig,
    CorpusConnectorConfig,
    GenerateConnectorConfig,
    PlanConnectorConfig,
    SessionConnectorConfig,
    ShellConnectorConfig,
    TerminalConnectorConfig,
    ToolManagerConnectorConfig,
    TriggerConnectorConfig,
    WorldConnectorConfig,
    native_connector_non_configurable_actions,
    parse_admin_config,
    parse_ai_manager_config,
    parse_ai_network_config,
    parse_assets_config,
    parse_browser_config,
    parse_computer_use_config,
    parse_corpus_config,
    parse_filesystem_config,
    parse_generate_config,
    parse_plan_config,
    parse_session_config,
    parse_shell_config,
    parse_terminal_config,
    parse_tool_manager_config,
    parse_trigger_config,
    parse_world_config,
)

PROFILE_SCHEMA_VERSION = 1


class ConnectorProfileValidationError(ValueError):
    def __init__(self, code: str, message: str, *, path: str | None = None) -> None:
        self.code = code
        self.path = path
        detail = f"{message} (path={path})" if path else message
        super().__init__(detail)


@dataclass(frozen=True)
class DomainResolution:
    connector_id: str
    domain: str
    config: dict[str, Any]
    provenance: dict[str, str]
    restrictions: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class _DomainAdapter:
    connector_id: str
    domain: str
    parser: Callable[[Any], Any]
    default_factory: Callable[[], Any]


_SHARED_ADAPTERS = (
    ("native-computer-use", "computer_use", parse_computer_use_config, ComputerUseConnectorConfig),
    ("native-browser", "browser", parse_browser_config, BrowserConnectorConfig),
    ("native-assets", "assets", parse_assets_config, AssetsConnectorConfig),
    ("native-plan", "plan", parse_plan_config, PlanConnectorConfig),
    ("native-session", "session", parse_session_config, SessionConnectorConfig),
    ("native-trigger", "trigger", parse_trigger_config, TriggerConnectorConfig),
    ("native-corpus", "corpus", parse_corpus_config, CorpusConnectorConfig),
    ("native-generate", "generate", parse_generate_config, GenerateConnectorConfig),
    ("native-world", "world", parse_world_config, WorldConnectorConfig),
    ("native-admin", "admin", parse_admin_config, AdminConnectorConfig),
)


_ADAPTERS: dict[tuple[str, str], _DomainAdapter] = {}
for _connector_id, _domain, _parser, _default_factory in _SHARED_ADAPTERS:
    _ADAPTERS[(_connector_id, _domain)] = _DomainAdapter(
        connector_id=_connector_id,
        domain=_domain,
        parser=_parser,
        default_factory=_default_factory,
    )


def _drop_ignored_policy_rows(connector_id: str, domain: str, value: Any) -> Any:
    """Drop policy rows the runtime ignores because the action is not configurable.

    The config spec owns that set (a computer-use stop must always work;
    observe is the runtime's own read). Profiles authored before a split stay
    valid: the rows are dropped exactly like the config parser drops them.
    """
    ignored = native_connector_non_configurable_actions(connector_id, domain)
    if not ignored or not isinstance(value, dict) or not isinstance(value.get("dangerous_actions"), dict):
        return value
    rows = {
        key: policy
        for key, policy in value["dangerous_actions"].items()
        if str(key or "").strip().lower() not in ignored
    }
    return {**value, "dangerous_actions": rows}


def _register(connector_id: str, domain: str, parser: Callable[[Any], Any], default_factory: Callable[[], Any]) -> None:
    _ADAPTERS[(connector_id, domain)] = _DomainAdapter(connector_id, domain, parser, default_factory)


_register("native-fs", "filesystem", parse_filesystem_config, FileSystemConfig)
_register("native-terminal", "terminal", parse_terminal_config, TerminalConnectorConfig)
_register("native-terminal", "shell", parse_shell_config, ShellConnectorConfig)
_register("native-ai-manager", "ai_manager", parse_ai_manager_config, AIManagerConnectorConfig)
_register("native-ai-network", "ai_network", parse_ai_network_config, AINetworkConnectorConfig)
_register("native-tool-manager", "tool_manager", parse_tool_manager_config, ToolManagerConnectorConfig)


# Connector-profile policy for managed, non-secret state owned elsewhere (OAuth
# accounts, approvals, live connection state, instance identity). Whether a key
# or value is a credential is decided by core.common.secret_classifier.
_MANAGED_KEY_PARTS = (
    "oauth",
    "approval",
    "connection_state",
    "connection_status",
    "connector_instance_id",
    "account_id",
)
_STORED_SENTINELS = frozenset({"$delete", "$inherit"})
_POLICY_RANK = {"allow": 0, "ask": 1, "deny": 2}
_SEMANTIC_RANK = {"off": 0, "warn": 1, "enforce": 2}
_FALLBACK_RANK = {"allow_unsandboxed": 0, "deny": 1}


def canonical_content_hash(value: Any) -> str:
    """Bare-hex SHA-256 of the shared canonical JSON bytes (stored in revision/override rows)."""
    try:
        return digest_hex(canonical_digest(value))
    except CanonicalJsonError as exc:
        raise ConnectorProfileValidationError(
            "non_canonical_payload", f"Profile payload is not canonical JSON: {exc}", path="$"
        ) from exc


def _normalized_key(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _assert_secret_free(
    value: Any,
    *,
    path: str = "$",
    seen: set[int] | None = None,
    parent_path: tuple[PathToken, ...] = (),
    url_value: bool = False,
) -> None:
    if seen is None:
        seen = set()
    if isinstance(value, (dict, list, tuple, set)):
        identity = id(value)
        if identity in seen:
            raise ConnectorProfileValidationError(
                "cyclic_payload", "Cyclic profile payload is not supported", path=path
            )
        seen.add(identity)

    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = _normalized_key(raw_key)
            child_path = f"{path}.{raw_key}"
            key_class = classify_key(str(raw_key), parent_path=parent_path)
            if (
                key in _STORED_SENTINELS
                or key_class is KeyClass.SECRET
                or any(part in key for part in _MANAGED_KEY_PARTS)
            ):
                raise ConnectorProfileValidationError(
                    "secret_or_managed_field",
                    "Secret, account, approval, connection, or stored directive fields are forbidden",
                    path=child_path,
                )
            _assert_secret_free(
                child,
                path=child_path,
                seen=seen,
                parent_path=(*parent_path, str(raw_key)),
                url_value=key_class is KeyClass.URL_FIELD,
            )
        return

    if isinstance(value, (list, tuple, set)):
        for index, child in enumerate(value):
            _assert_secret_free(
                child, path=f"{path}[{index}]", seen=seen, parent_path=(*parent_path, index), url_value=url_value
            )
        return

    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _STORED_SENTINELS or scan_value(value) or (url_value and sanitize_url(value)[1]):
            raise ConnectorProfileValidationError(
                "secret_or_managed_value",
                "Secret-like values and stored directives are forbidden",
                path=path,
            )


def assert_connector_profile_secret_free(value: Any, *, path: str = "$") -> None:
    """Reject credential-, account-, connection-, or stored-directive-shaped data."""

    _assert_secret_free(value, path=path)


def _default_mapping(adapter: _DomainAdapter) -> dict[str, Any]:
    default_value = adapter.default_factory()
    if not is_dataclass(default_value):
        raise RuntimeError(
            f"Connector profile adapter default is not a dataclass: {adapter.connector_id}/{adapter.domain}"
        )
    return asdict(default_value)


def _validate_sparse_shape(
    value: Any,
    schema: Any,
    *,
    path: str,
    allow_managed_fields: bool = False,
) -> None:
    if not isinstance(value, dict):
        raise ConnectorProfileValidationError("invalid_sparse_config", "Domain config must be an object", path=path)
    if not isinstance(schema, dict):
        raise ConnectorProfileValidationError("invalid_adapter_schema", "Adapter schema is invalid", path=path)

    for raw_key, child in value.items():
        key = str(raw_key)
        child_path = f"{path}.{key}"
        if key.startswith("force_") and not allow_managed_fields:
            raise ConnectorProfileValidationError(
                "managed_elsewhere_field",
                "force_* fields are managed outside Connector Profiles",
                path=child_path,
            )
        if key not in schema:
            raise ConnectorProfileValidationError(
                "unknown_config_field", "Unknown connector config field", path=child_path
            )
        schema_value = schema[key]
        if child is None:
            if schema_value is not None:
                raise ConnectorProfileValidationError(
                    "non_nullable_config_field",
                    "null is allowed only for existing nullable fields",
                    path=child_path,
                )
            continue
        if isinstance(schema_value, dict):
            if not isinstance(child, dict):
                raise ConnectorProfileValidationError(
                    "invalid_config_field_type", "Expected an object", path=child_path
                )
            if not schema_value and key in {"dangerous_actions", "field_policies"}:
                for policy_key, policy_value in child.items():
                    policy_path = f"{child_path}.{policy_key}"
                    if not str(policy_key or "").strip():
                        raise ConnectorProfileValidationError(
                            "invalid_policy", "Policy key must be non-empty", path=policy_path
                        )
                    if str(policy_value or "").strip().lower() not in _POLICY_RANK:
                        raise ConnectorProfileValidationError(
                            "invalid_policy", "Policy must be allow, ask, or deny", path=policy_path
                        )
            else:
                _validate_sparse_shape(
                    child,
                    schema_value,
                    path=child_path,
                    allow_managed_fields=allow_managed_fields,
                )
        elif isinstance(schema_value, list):
            if not isinstance(child, list):
                raise ConnectorProfileValidationError("invalid_config_field_type", "Expected a list", path=child_path)
        elif isinstance(schema_value, bool):
            if not isinstance(child, bool):
                raise ConnectorProfileValidationError(
                    "invalid_config_field_type", "Expected a boolean", path=child_path
                )
        elif isinstance(schema_value, int) and not isinstance(schema_value, bool):
            if not isinstance(child, int) or isinstance(child, bool):
                raise ConnectorProfileValidationError(
                    "invalid_config_field_type", "Expected an integer", path=child_path
                )
        elif isinstance(schema_value, str):
            if not isinstance(child, str):
                raise ConnectorProfileValidationError("invalid_config_field_type", "Expected a string", path=child_path)


def validate_profile_entries(entries: Any) -> dict[str, Any]:
    _assert_secret_free(entries)
    if not isinstance(entries, dict):
        raise ConnectorProfileValidationError("invalid_profile_entries", "Profile entries must be an object")

    normalized: dict[str, Any] = {}
    for raw_connector_id, raw_entry in entries.items():
        connector_id = str(raw_connector_id or "").strip()
        path = f"$.{connector_id or raw_connector_id}"
        if not connector_id or not isinstance(raw_entry, dict):
            raise ConnectorProfileValidationError(
                "invalid_connector_entry", "Connector entry must be an object", path=path
            )
        if set(raw_entry) != {"configs"}:
            raise ConnectorProfileValidationError(
                "invalid_connector_entry",
                "V1 connector entries contain exactly one configs object",
                path=path,
            )
        configs = raw_entry.get("configs")
        if not isinstance(configs, dict) or not configs:
            raise ConnectorProfileValidationError(
                "invalid_connector_configs", "configs must be a non-empty object", path=f"{path}.configs"
            )

        normalized_configs: dict[str, Any] = {}
        for raw_domain, raw_config in configs.items():
            domain = str(raw_domain or "").strip()
            adapter = _ADAPTERS.get((connector_id, domain))
            if adapter is None:
                raise ConnectorProfileValidationError(
                    "unsupported_profile_config",
                    "Connector/domain has no registered secret-free V1 adapter",
                    path=f"{path}.configs.{domain}",
                )
            raw_config = _drop_ignored_policy_rows(connector_id, domain, raw_config)
            _validate_sparse_shape(raw_config, _default_mapping(adapter), path=f"{path}.configs.{domain}")
            _validate_ranked_semantic_value(connector_id, domain, raw_config)
            # Parse a complete materialized mapping only to validate canonical values.
            complete = _deep_overlay(_default_mapping(adapter), raw_config)
            parsed = adapter.parser(complete)
            parsed_mapping = asdict(parsed) if is_dataclass(parsed) else None
            if not isinstance(parsed_mapping, dict):
                raise ConnectorProfileValidationError(
                    "invalid_adapter_result", "Connector parser returned an invalid result", path=path
                )
            normalized_configs[domain] = json.loads(json.dumps(raw_config))
        normalized[connector_id] = {"configs": normalized_configs}
    return normalized


def _deep_overlay(parent: Any, child: Any) -> Any:
    if isinstance(parent, dict) and isinstance(child, dict):
        merged = {key: _clone(value) for key, value in parent.items()}
        for key, value in child.items():
            merged[key] = _deep_overlay(merged[key], value) if key in merged else _clone(value)
        return merged
    return _clone(child)


def _clone(value: Any) -> Any:
    return json.loads(json.dumps(value))


_NETWORK_MODE_RANK = {"inherit": 0, "deny_all": 1}
_READINESS_FILTER_RANK = {"off": 0, "annotate": 1, "hide_unusable": 2, "require_usable": 3}
# Computer use: "grant" (only granted apps) is stricter than "open"; an app tier
# only narrows from full control down to deny. The tier vocabulary and its order
# come from contracts/computer_use (COMPUTER_USE_APP_TIERS, least permissive
# first); a lower rank here is more permissive.
_ACCESS_MODE_RANK = {"open": 0, "grant": 1}
_APP_TIER_RANK = {
    tier: len(COMPUTER_USE_APP_TIERS) - 1 - index for index, tier in enumerate(COMPUTER_USE_APP_TIERS)
}
_RANKED_STRATEGIES: dict[str, dict[str, int]] = {
    "semantic_mode": _SEMANTIC_RANK,
    "fallback_policy": _FALLBACK_RANK,
    "network_mode": _NETWORK_MODE_RANK,
    "readiness_filter": _READINESS_FILTER_RANK,
    "access_mode": _ACCESS_MODE_RANK,
    "app_tier": _APP_TIER_RANK,
}


def _compose_shell_command_rules(parent: list[Any], child: list[Any], *, path: str) -> list[dict[str, str]]:
    """deny/ask rules accumulate; allow rules survive only where every layer allows."""
    from kait_os_main.services.system.config_provider import parse_shell_command_rules

    try:
        parent_rules = parse_shell_command_rules(parent)
        child_rules = parse_shell_command_rules(child)
    except ValueError as exc:
        raise ConnectorProfileValidationError("invalid_restrictive_value", str(exc), path=path) from exc
    restrictive = [rule for rule in (*parent_rules, *child_rules) if rule.effect != "allow"]
    child_allows = {rule for rule in child_rules if rule.effect == "allow"}
    allows = [rule for rule in parent_rules if rule.effect == "allow" and rule in child_allows]
    merged = list(dict.fromkeys((*restrictive, *allows)))
    return [{"pattern": rule.pattern, "effect": rule.effect} for rule in merged]


def _paths(*values: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(part for part in value.split(".") if part) for value in values)


_FIELD_SEMANTICS: dict[tuple[str, str], dict[tuple[str, ...], str]] = {}
_POLICY_CONTAINERS: dict[tuple[str, str], frozenset[tuple[str, ...]]] = {}


def _register_field_semantics(
    connector_id: str,
    domain: str,
    *,
    false_sticky: tuple[tuple[str, ...], ...] = (),
    true_sticky: tuple[tuple[str, ...], ...] = (),
    finite_cap: tuple[tuple[str, ...], ...] = (),
    zero_disabled_cap: tuple[tuple[str, ...], ...] = (),
    nullable_cap: tuple[tuple[str, ...], ...] = (),
    allow_set: tuple[tuple[str, ...], ...] = (),
    closed_allow_set: tuple[tuple[str, ...], ...] = (),
    deny_union: tuple[tuple[str, ...], ...] = (),
    replace: tuple[tuple[str, ...], ...] = (),
    sticky_nonempty: tuple[tuple[str, ...], ...] = (),
    managed: tuple[tuple[str, ...], ...] = (),
    semantic_mode: tuple[tuple[str, ...], ...] = (),
    fallback_policy: tuple[tuple[str, ...], ...] = (),
    network_mode: tuple[tuple[str, ...], ...] = (),
    readiness_filter: tuple[tuple[str, ...], ...] = (),
    access_mode: tuple[tuple[str, ...], ...] = (),
    app_tier: tuple[tuple[str, ...], ...] = (),
    command_rules: tuple[tuple[str, ...], ...] = (),
    policy_containers: tuple[tuple[str, ...], ...] = (("dangerous_actions",),),
    has_enabled: bool = True,
) -> None:
    key = (connector_id, domain)
    if key in _FIELD_SEMANTICS:
        raise RuntimeError(f"Duplicate Connector Profile field semantics: {connector_id}/{domain}")
    strategies: dict[tuple[str, ...], str] = {}
    groups = {
        "false_sticky": (("enabled",), *false_sticky) if has_enabled else false_sticky,
        "true_sticky": true_sticky,
        "finite_cap": finite_cap,
        "zero_disabled_cap": zero_disabled_cap,
        "nullable_cap": nullable_cap,
        "allow_set": allow_set,
        "closed_allow_set": closed_allow_set,
        "deny_union": deny_union,
        "replace": replace,
        "sticky_nonempty": sticky_nonempty,
        "managed": managed,
        "semantic_mode": semantic_mode,
        "fallback_policy": fallback_policy,
        "network_mode": network_mode,
        "readiness_filter": readiness_filter,
        "access_mode": access_mode,
        "app_tier": app_tier,
        "command_rules": command_rules,
    }
    for strategy, paths in groups.items():
        for path in paths:
            if path in strategies:
                raise RuntimeError(
                    f"Duplicate Connector Profile field strategy: {connector_id}/{domain}/{'.'.join(path)}"
                )
            strategies[path] = strategy
    _FIELD_SEMANTICS[key] = strategies
    _POLICY_CONTAINERS[key] = frozenset(policy_containers)


_register_field_semantics(
    "native-admin",
    "admin",
    false_sticky=_paths("allow_backend_logs", "allow_runtime_control"),
)
_register_field_semantics(
    "native-ai-manager",
    "ai_manager",
    false_sticky=_paths(
        "profile.enabled",
        "creation.enabled",
        "creation.agent_create_enabled",
        "creation.ai_create_enabled",
        "creation.allow_system_prompt_override",
        "creation.allow_runtime_tools",
        "creation.allow_provider_model_override",
        "creation.allow_reasoning_override",
        "creation.allow_active_processor_template",
    ),
    allow_set=_paths(
        "profile.allowed_fields",
        "creation.allowed_category_prefixes",
        "creation.allowed_presets",
    ),
    replace=_paths("profile.target_scope"),
    policy_containers=(("dangerous_actions",), ("profile", "field_policies")),
)
_register_field_semantics(
    "native-ai-network",
    "ai_network",
    false_sticky=_paths(
        "scan.enabled",
        "scan.include_capability_details",
        "delegation.enabled",
        "fetch.enabled",
        "fetch.allow_request_cancel_if_processing",
    ),
    finite_cap=_paths(
        "scan.max_results_limit",
        "scan.description_max_chars_limit",
        "delegation.max_sync_timeout_seconds",
        "delegation.max_auto_continue_attempts",
        "delegation.max_attachment_count",
        "delegation.max_attachment_bytes_per_file",
        "delegation.max_total_attachment_bytes",
        "delegation.max_inline_attachment_bytes",
        "delegation.max_parsed_attachment_chars",
        "delegation.max_delegation_depth",
        "delegation.max_concurrent_delegations",
        "fetch.max_wait_timeout_seconds",
        "fetch.max_auto_continue_attempts",
    ),
    zero_disabled_cap=_paths(
        "delegation.active_tool_sync_wait_cap_seconds",
        "fetch.active_tool_fetch_wait_cap_seconds",
    ),
    allow_set=_paths(
        "scan.allowed_modes",
        "scan.allowed_fields",
        "scan.allowed_match_fields",
        "scan.allowed_category_prefixes",
        "delegation.allowed_execution_modes",
        "delegation.allowed_target_category_prefixes",
        "delegation.allowed_attachment_modes",
    ),
    replace=_paths(
        "delegation.default_execution_mode",
        "delegation.default_sync_timeout_seconds",
        "delegation.default_wait_forever",
        "delegation.default_auto_continue_on_incomplete",
        "delegation.default_attachment_mode",
        "fetch.default_mark_seen",
        "fetch.default_wait_if_processing",
        "fetch.default_wait_timeout_seconds",
        "fetch.default_wait_forever",
        "fetch.default_auto_continue_on_incomplete",
    ),
    managed=_paths(
        "delegation.force_execution_mode",
        "delegation.force_wait_forever",
        "delegation.force_auto_continue_on_incomplete",
        "delegation.force_attachment_mode",
        "fetch.force_mark_seen",
        "fetch.force_wait_if_processing",
        "fetch.force_wait_forever",
        "fetch.force_auto_continue_on_incomplete",
    ),
)
_register_field_semantics(
    "native-assets",
    "assets",
    false_sticky=_paths("allow_runtime_asset_provision", "allow_media_perception"),
    finite_cap=_paths("max_bytes_per_source", "max_total_bytes"),
)
_register_field_semantics(
    "native-browser",
    "browser",
    false_sticky=_paths(
        "allow_script_execution",
        "allow_file_url_navigation",
        "allow_same_user_session_sharing",
        "allow_download_collection",
    ),
    true_sticky=_paths("require_visible_attachment"),
    closed_allow_set=_paths("allowed_runtimes"),
)
_register_field_semantics(
    "native-computer-use",
    "computer_use",
    false_sticky=_paths("allow_sensitive_field_input", "allow_system_key_combos"),
    finite_cap=_paths("idle_timeout_seconds"),
    # Access narrows open -> grant; category tiers narrow full > click > read > deny.
    access_mode=_paths("access_mode"),
    app_tier=_paths(*CATEGORY_TIER_FIELDS),
)
_register_field_semantics(
    "native-corpus",
    "corpus",
    false_sticky=_paths("allow_overwrite", "allow_delete"),
    finite_cap=_paths("max_content_chars", "max_batch_paths"),
    allow_set=_paths("allowed_kinds", "allowed_context_projections"),
)
_register_field_semantics(
    "native-fs",
    "filesystem",
    false_sticky=_paths("unrestricted"),
    true_sticky=_paths("read_only"),
    nullable_cap=_paths("max_output_chars"),
    allow_set=_paths("allowed_paths"),
    has_enabled=False,
)
_register_field_semantics(
    "native-generate",
    "generate",
    false_sticky=_paths("allow_binding_mutation", "allow_task_mutation"),
    finite_cap=_paths("max_sources"),
    allow_set=_paths("allowed_scopes"),
    replace=_paths("preferred_binding_set"),
)
_register_field_semantics(
    "native-plan",
    "plan",
    false_sticky=_paths("allow_goal_state"),
    finite_cap=_paths("max_steps", "max_todos"),
    allow_set=_paths("allowed_scopes"),
)
_register_field_semantics(
    "native-session",
    "session",
    false_sticky=_paths("allow_canonical_turn_transcript", "allow_metadata_json"),
    finite_cap=_paths("max_search_limit", "max_context_window", "max_read_chars"),
    allow_set=_paths("allowed_session_scopes", "allowed_include_tools"),
)
_register_field_semantics(
    "native-terminal",
    "shell",
    true_sticky=_paths("sandbox.enabled", "sandbox.require_supported_backend"),
    allow_set=_paths("allowed_working_directories", "sandbox.write_allow_paths"),
    deny_union=_paths("sandbox.read_deny_paths"),
    replace=_paths("default_profile", "default_encoding", "sandbox.backend"),
    semantic_mode=_paths("semantic_validation_mode"),
    fallback_policy=_paths("sandbox.fallback_policy"),
    network_mode=_paths("sandbox.network_mode"),
    command_rules=_paths("command_rules"),
)
_register_field_semantics(
    "native-terminal",
    "terminal",
    finite_cap=_paths("max_terminals", "terminal_ttl_seconds"),
    allow_set=_paths("allowed_shell_modes", "allowed_shells", "allowed_working_directories"),
    replace=_paths("default_shell_mode", "default_shell", "ansi_mode"),
    sticky_nonempty=_paths("sandbox_root"),
)
_register_field_semantics(
    "native-tool-manager",
    "tool_manager",
    false_sticky=_paths(
        "discovery.enabled",
        "discovery.allow_include_definition",
        "discovery.allow_include_implementation",
        "binding.enabled",
        "binding.allow_bind",
        "binding.allow_unbind",
        "env.enabled",
        "env.check_env_enabled",
        "env.env_keys_enabled",
        "env.reveal_env_key_names",
        "delete.enabled",
        "delete.allow_delete",
    ),
    finite_cap=_paths(
        "discovery.max_list_limit",
        "discovery.max_categories_limit",
        "binding.max_batch_targets",
    ),
    allow_set=_paths(
        "discovery.allowed_scopes",
        "discovery.allowed_category_prefixes",
        "binding.allowed_tool_category_prefixes",
        "binding.allowed_processor_ids",
        "env.allowed_env_categories",
        "env.readiness_filter_actions",
    ),
    replace=_paths("discovery.default_scope", "env.default_runtime_auth_probe"),
    managed=_paths("env.force_runtime_auth_probe"),
    readiness_filter=_paths("env.readiness_filter"),
)
_register_field_semantics(
    "native-trigger",
    "trigger",
    false_sticky=_paths(
        "allow_schedule_triggers",
        "allow_webhook_triggers",
        "allow_event_bus_triggers",
    ),
    finite_cap=_paths("max_invocations_cap"),
    allow_set=_paths("allowed_trigger_types"),
)
_register_field_semantics(
    "native-world",
    "world",
    false_sticky=_paths("allow_binding_mutation", "allow_external_search", "allow_url_open"),
    allow_set=_paths("allowed_scopes"),
    replace=_paths("preferred_binding_set"),
)


def _iter_leaf_paths(value: Any, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if isinstance(value, dict):
        leaves: list[tuple[str, ...]] = []
        for key, child in value.items():
            leaves.extend(_iter_leaf_paths(child, (*path, str(key))))
        return leaves
    return [path]


def _field_strategy(connector_id: str, domain: str, path: tuple[str, ...]) -> str | None:
    key = (connector_id, domain)
    exact = _FIELD_SEMANTICS.get(key, {}).get(path)
    if exact is not None:
        return exact
    for container in _POLICY_CONTAINERS.get(key, frozenset()):
        if len(path) == len(container) + 1 and path[: len(container)] == container:
            return "policy"
    return None


def assert_registered_field_semantics_complete() -> dict[str, int]:
    missing_adapters = sorted(set(_ADAPTERS) - set(_FIELD_SEMANTICS))
    extra_adapters = sorted(set(_FIELD_SEMANTICS) - set(_ADAPTERS))
    missing_fields: list[str] = []
    extra_fields: list[str] = []
    classified = 0
    for key, adapter in sorted(_ADAPTERS.items()):
        schema = _default_mapping(adapter)
        leaf_paths = set(_iter_leaf_paths(schema))
        for path in sorted(leaf_paths):
            if _field_strategy(*key, path) is None:
                missing_fields.append(f"{key[0]}/{key[1]}/{'.'.join(path)}")
            else:
                classified += 1
        for path in sorted(_FIELD_SEMANTICS.get(key, {})):
            cursor: Any = schema
            for part in path:
                if not isinstance(cursor, dict) or part not in cursor:
                    extra_fields.append(f"{key[0]}/{key[1]}/{'.'.join(path)}")
                    break
                cursor = cursor[part]
        for container in sorted(_POLICY_CONTAINERS.get(key, frozenset())):
            cursor = schema
            for part in container:
                if not isinstance(cursor, dict) or part not in cursor:
                    extra_fields.append(f"{key[0]}/{key[1]}/{'.'.join(container)}.*")
                    break
                cursor = cursor[part]
            else:
                if not isinstance(cursor, dict):
                    extra_fields.append(f"{key[0]}/{key[1]}/{'.'.join(container)}.*")
    if missing_adapters or extra_adapters or missing_fields or extra_fields:
        raise RuntimeError(
            "Connector Profile field semantics registry drift: "
            f"missing_adapters={missing_adapters}, extra_adapters={extra_adapters}, "
            f"missing_fields={missing_fields}, extra_fields={extra_fields}"
        )
    return {"adapters": len(_ADAPTERS), "classified_default_leaves": classified}


_FIELD_SEMANTICS_COVERAGE = assert_registered_field_semantics_complete()


def _validate_ranked_semantic_value(
    connector_id: str,
    domain: str,
    value: Any,
    *,
    path: tuple[str, ...] = (),
) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _validate_ranked_semantic_value(
                connector_id,
                domain,
                child,
                path=(*path, str(key)),
            )
        return
    strategy = _field_strategy(connector_id, domain, path)
    ranks = _RANKED_STRATEGIES.get(str(strategy))
    if ranks is not None:
        normalized = str(value or "").strip().lower()
        if normalized not in ranks:
            raise ConnectorProfileValidationError(
                "invalid_restrictive_enum",
                f"Unsupported restrictive enum value; expected one of {sorted(ranks)}",
                path=".".join(path),
            )


def _restrict_value(
    parent: Any,
    child: Any,
    *,
    connector_id: str,
    domain: str,
    path: tuple[str, ...],
) -> Any:
    strategy = _field_strategy(connector_id, domain, path)
    dotted = ".".join(path)
    if strategy is None:
        raise ConnectorProfileValidationError(
            "unclassified_restrictive_field",
            "Connector Profile field has no registered restrictive semantics",
            path=dotted,
        )
    if strategy == "policy":
        parent_policy = str(parent or "allow").lower()
        child_policy = str(child or "ask").lower()
        if parent_policy not in _POLICY_RANK or child_policy not in _POLICY_RANK:
            raise ConnectorProfileValidationError("invalid_policy", "Policy must be allow, ask, or deny", path=dotted)
        return max((parent_policy, child_policy), key=lambda item: _POLICY_RANK[item])
    if strategy in _RANKED_STRATEGIES:
        ranks = _RANKED_STRATEGIES[strategy]
        parent_value = str(parent or "").strip().lower()
        child_value = str(child or "").strip().lower()
        if parent_value not in ranks or child_value not in ranks:
            raise ConnectorProfileValidationError(
                "invalid_restrictive_enum",
                f"Unsupported restrictive enum value; expected one of {sorted(ranks)}",
                path=dotted,
            )
        return max((parent_value, child_value), key=lambda item: ranks[item])
    if strategy == "false_sticky" and isinstance(parent, bool) and isinstance(child, bool):
        return parent and child
    if strategy == "true_sticky" and isinstance(parent, bool) and isinstance(child, bool):
        return parent or child
    if (
        strategy == "finite_cap"
        and isinstance(parent, int)
        and not isinstance(parent, bool)
        and isinstance(child, int)
        and not isinstance(child, bool)
    ):
        return min(parent, child)
    if (
        strategy == "zero_disabled_cap"
        and isinstance(parent, int)
        and not isinstance(parent, bool)
        and isinstance(child, int)
        and not isinstance(child, bool)
    ):
        if parent <= 0:
            return child
        if child <= 0:
            return parent
        return min(parent, child)
    if strategy == "nullable_cap":
        if parent is None:
            return _clone(child)
        if child is None:
            return _clone(parent)
        if (
            isinstance(parent, int)
            and not isinstance(parent, bool)
            and isinstance(child, int)
            and not isinstance(child, bool)
        ):
            return min(parent, child)
    if strategy == "allow_set" and isinstance(parent, list) and isinstance(child, list):
        if not parent:
            return _clone(child)
        if not child:
            return _clone(parent)
        child_set = {json.dumps(item, sort_keys=True) for item in child}
        intersection = [_clone(item) for item in parent if json.dumps(item, sort_keys=True) in child_set]
        if not intersection:
            raise ConnectorProfileValidationError(
                "empty_restrictive_intersection",
                "Disjoint allow-lists cannot be represented safely by this runtime",
                path=dotted,
            )
        return intersection
    if strategy == "closed_allow_set" and isinstance(parent, list) and isinstance(child, list):
        # Unlike allow_set, an empty list is an explicit "nothing is allowed"
        # floor rather than an absent constraint, so no layer can widen it back
        # and a disjoint pair resolves to the empty floor instead of failing.
        if not parent or not child:
            return []
        child_set = {json.dumps(item, sort_keys=True) for item in child}
        return [_clone(item) for item in parent if json.dumps(item, sort_keys=True) in child_set]
    if strategy == "deny_union" and isinstance(parent, list) and isinstance(child, list):
        return list(dict.fromkeys([*parent, *child]))
    if strategy == "command_rules" and isinstance(parent, list) and isinstance(child, list):
        return _compose_shell_command_rules(parent, child, path=dotted)
    if strategy == "sticky_nonempty":
        return _clone(parent if parent not in (None, "") else child)
    if strategy == "replace":
        return _clone(child)
    if strategy == "managed":
        raise ConnectorProfileValidationError(
            "managed_elsewhere_field",
            "Managed runtime fields cannot be authored by Connector Profiles",
            path=dotted,
        )
    raise ConnectorProfileValidationError(
        "invalid_restrictive_value",
        f"Field value does not satisfy its {strategy} restrictive strategy",
        path=dotted,
    )


def _compose_restrictive(
    current: Any,
    layer: Any,
    *,
    connector_id: str,
    domain: str,
    source: str,
    provenance: dict[str, str],
    restrictions: dict[str, dict[str, Any]],
    path: tuple[str, ...] = (),
) -> Any:
    if isinstance(current, dict) and isinstance(layer, dict):
        merged = {key: _clone(value) for key, value in current.items()}
        for key, child in layer.items():
            child_path = (*path, str(key))
            dotted = ".".join(child_path)
            if key in merged and isinstance(merged[key], dict) and isinstance(child, dict):
                merged[key] = _compose_restrictive(
                    merged[key],
                    child,
                    connector_id=connector_id,
                    domain=domain,
                    source=source,
                    provenance=provenance,
                    restrictions=restrictions,
                    path=child_path,
                )
            elif key in merged:
                resolved = _restrict_value(
                    merged[key],
                    child,
                    connector_id=connector_id,
                    domain=domain,
                    path=child_path,
                )
                merged[key] = resolved
                if resolved != child:
                    restrictions[dotted] = {
                        "attempted_source": source,
                        "restrictive_source": provenance.get(
                            dotted,
                            "user_or_deployment_default",
                        ),
                        "attempted_value": _clone(child),
                        "effective_value": _clone(resolved),
                        "strategy": _field_strategy(connector_id, domain, child_path),
                    }
                if resolved != current.get(key):
                    if resolved == child:
                        restrictions.pop(dotted, None)
                    provenance[dotted] = source
            else:
                if _field_strategy(connector_id, domain, child_path) != "policy":
                    raise ConnectorProfileValidationError(
                        "unclassified_restrictive_field",
                        "Sparse field is absent from the registered adapter default",
                        path=dotted,
                    )
                merged[key] = _restrict_value(
                    "allow",
                    child,
                    connector_id=connector_id,
                    domain=domain,
                    path=child_path,
                )
                provenance[dotted] = source
        return merged
    return _clone(layer)


def resolve_domain_config(
    *,
    connector_id: str,
    domain: str,
    base_config: Mapping[str, Any] | Any,
    layers: tuple[tuple[str, Mapping[str, Any]], ...] | list[tuple[str, Mapping[str, Any]]],
) -> DomainResolution:
    adapter = _ADAPTERS.get((connector_id, domain))
    if adapter is None:
        raise ConnectorProfileValidationError(
            "unsupported_profile_config",
            "Connector/domain has no registered secret-free V1 adapter",
            path=f"{connector_id}.{domain}",
        )
    base_mapping = _drop_ignored_policy_rows(
        connector_id,
        domain,
        asdict(base_config) if is_dataclass(base_config) else dict(base_config),
    )
    # Typed provider base configs may contain runtime-owned compatibility fields
    # such as AI Network force_* controls. Connector Profile sparse layers must
    # never author those fields, but admission still has to preserve the provider's
    # already-resolved base value in the immutable execution snapshot.
    _validate_sparse_shape(
        base_mapping,
        _default_mapping(adapter),
        path=f"base.{connector_id}.{domain}",
        allow_managed_fields=True,
    )
    _validate_ranked_semantic_value(connector_id, domain, base_mapping)
    effective = _deep_overlay(_default_mapping(adapter), base_mapping)
    provenance: dict[str, str] = {}
    restrictions: dict[str, dict[str, Any]] = {}
    for source, sparse in layers:
        _assert_secret_free(sparse, path=f"{source}.{connector_id}.{domain}")
        sparse = _drop_ignored_policy_rows(connector_id, domain, sparse)
        _validate_sparse_shape(sparse, _default_mapping(adapter), path=f"{source}.{connector_id}.{domain}")
        _validate_ranked_semantic_value(connector_id, domain, sparse)
        effective = _compose_restrictive(
            effective,
            sparse,
            connector_id=connector_id,
            domain=domain,
            source=str(source),
            provenance=provenance,
            restrictions=restrictions,
        )
    parsed = adapter.parser(effective)
    parsed_mapping = asdict(parsed) if is_dataclass(parsed) else None
    if not isinstance(parsed_mapping, dict):
        raise ConnectorProfileValidationError("invalid_adapter_result", "Connector parser returned an invalid result")
    return DomainResolution(
        connector_id=connector_id,
        domain=domain,
        config=parsed_mapping,
        provenance=provenance,
        restrictions=restrictions,
    )


def list_registered_adapters() -> list[dict[str, str]]:
    return [{"connector_id": connector_id, "domain": domain} for connector_id, domain in sorted(_ADAPTERS)]
