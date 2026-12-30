"""Native connector config-provider runtime policy SSOT.

This module owns the env-backed policy configs for native capability connectors
that do not already have a deeper runtime-specific provider such as filesystem,
shell, terminal, AI network, AI manager, or tool manager.

Resolution order for every config:
1) request context override (<domain>_config / <domain>_config_json)
2) user env DB key (<DOMAIN>_CONFIG)
3) process env var (<DOMAIN>_CONFIG)
4) typed defaults

The connector manifest remains catalog/UI disclosure. Runtime allow/ask/deny and
feature caps are resolved here and consumed by ToolPermissionService plus the
manual-exposure policy hook.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

from kait_os_main.contracts.browser.public_action_policy import (
    normalize_browser_action_name,
    resolve_browser_action_policy_families,
    resolve_browser_sequence_step_kind,
)
from kait_os_main.contracts.computer_use.access import (
    ACCESS_MODE_FALLBACK,
    COMPUTER_USE_ACCESS_MODES,
)
from kait_os_main.contracts.computer_use.actions import (
    COMPUTER_USE_APP_TIERS,
    COMPUTER_USE_NON_CONFIGURABLE_ACTION_NAMES,
    COMPUTER_USE_STOP_ACTION_NAMES,
)
from kait_os_main.contracts.computer_use.categories import (
    CATEGORY_TIER_FALLBACK,
    CATEGORY_TIER_FIELDS,
)
from kait_os_main.contracts.computer_use.stop import (
    COMPUTER_USE_STOP_HANDLER,
    resolve_native_stop_action,
)
from kait_os_main.contracts.computer_use.validation import (
    validate_request as validate_computer_use_request,
)
from kait_os_main.utils.db_session_state import is_db_session_usable

from ..contracts import (
    DEFAULT_ADMIN_DANGEROUS_ACTIONS,
    DEFAULT_ASSETS_DANGEROUS_ACTIONS,
    DEFAULT_BROWSER_DANGEROUS_ACTIONS,
    DEFAULT_COMPUTER_USE_DANGEROUS_ACTIONS,
    DEFAULT_CORPUS_DANGEROUS_ACTIONS,
    DEFAULT_GENERATE_DANGEROUS_ACTIONS,
    DEFAULT_COMMONS_DANGEROUS_ACTIONS,
    DEFAULT_KAIT_DANGEROUS_ACTIONS,
    DEFAULT_PLAN_DANGEROUS_ACTIONS,
    DEFAULT_SESSION_DANGEROUS_ACTIONS,
    DEFAULT_SKILLS_DANGEROUS_ACTIONS,
    DEFAULT_TRIGGER_DANGEROUS_ACTIONS,
    DEFAULT_WORLD_DANGEROUS_ACTIONS,
    VALID_ADMIN_ACTIONS,
    VALID_ASSETS_ACTIONS,
    VALID_BROWSER_ACTIONS,
    VALID_BROWSER_RUNTIMES,
    VALID_COMPUTER_USE_ACTIONS,
    VALID_CORPUS_ACTIONS,
    VALID_CORPUS_KINDS,
    VALID_CORPUS_PROJECTIONS,
    VALID_GENERATE_ACTIONS,
    VALID_GENERATE_SCOPES,
    VALID_COMMONS_ACTIONS,
    VALID_KAIT_ACTIONS,
    VALID_KAIT_SURFACES,
    VALID_PLAN_ACTIONS,
    VALID_PLAN_SCOPES,
    VALID_SESSION_ACTIONS,
    VALID_SESSION_INCLUDE_TOOLS,
    VALID_SESSION_SCOPES,
    VALID_SKILLS_ACTIONS,
    VALID_TRIGGER_ACTIONS,
    VALID_TRIGGER_TYPES,
    VALID_WORLD_ACTIONS,
    VALID_WORLD_SCOPES,
    AdminConnectorConfig,
    AssetsConnectorConfig,
    BrowserConnectorConfig,
    ComputerUseConnectorConfig,
    CorpusConnectorConfig,
    GenerateConnectorConfig,
    CommonsConnectorConfig,
    KaitConnectorConfig,
    PlanConnectorConfig,
    SessionConnectorConfig,
    SkillsConnectorConfig,
    TriggerConnectorConfig,
    WorldConnectorConfig,
)
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
    parse_json_value,
)
from .browser_runtimes import browser_allowed_runtimes_denial
from .common import merge_tool_execution_context as _merge_tool_execution_context

USER_PROFILE_FIELDS = ("display_name", "username", "description", "profile_image_url")
_USER_PROFILE_ACTIONS = {"read": "allow"}


@dataclass(frozen=True)
class UserConnectorConfig:
    enabled: bool = False
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(_USER_PROFILE_ACTIONS))
    share_display_name: bool = False
    share_username: bool = False
    share_description: bool = False
    share_profile_image_url: bool = False


PolicyConfig = (
    ComputerUseConnectorConfig
    | BrowserConnectorConfig
    | AssetsConnectorConfig
    | PlanConnectorConfig
    | SessionConnectorConfig
    | SkillsConnectorConfig
    | TriggerConnectorConfig
    | CorpusConnectorConfig
    | GenerateConnectorConfig
    | WorldConnectorConfig
    | AdminConnectorConfig
    | CommonsConnectorConfig
    | KaitConnectorConfig
    | UserConnectorConfig
)

ConfigFactory = Callable[[], PolicyConfig]


@dataclass(frozen=True)
class _ConfigSpec:
    key: str
    connector_id: str = field(init=False)
    env_key: str = field(init=False)
    request_key: str = field(init=False)
    request_json_key: str = field(init=False)
    factory: ConfigFactory
    default_actions: Mapping[str, str]
    valid_actions: frozenset[str]
    bool_fields: tuple[str, ...] = ()
    int_fields: Mapping[str, tuple[int, int]] | None = None
    list_fields: Mapping[str, frozenset[str] | None] | None = None
    # List fields where an explicitly authored empty value means "nothing is
    # allowed" instead of falling back to the typed default. An absent or null
    # value still defaults, so the two cases stay distinguishable.
    empty_list_means_none: frozenset[str] = frozenset()
    string_fields: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    # Actions that are never allow/ask/deny rows: the parser drops them from
    # dangerous_actions and the gate allows them while the connector is enabled.
    non_configurable_actions: frozenset[str] = frozenset()
    # The subset that must work even when the connector is disabled or its
    # policy store is unavailable (a stop must always stop).
    stop_actions: frozenset[str] = frozenset()
    # (module, function) of the native handler that performs those stops. Only
    # a manual bound to exactly this handler gets the executor-wide stop
    # exemption, so a user-authored tool copying the name/metadata never does.
    stop_handler: tuple[str, str] | None = None
    # Closed string choices as an ordered tuple: declared order is the display
    # order end to end. An absent/blank value keeps the typed default; a value
    # outside the choices takes the spec's fail-closed fallback, never itself.
    enum_fields: Mapping[str, tuple[str, ...]] | None = None
    enum_fallbacks: Mapping[str, str] | None = None
    # Publish describe_native_connector_policy() in the connector's public
    # metadata so Studio renders rows/fields from this spec, not a copy.
    public_policy_descriptor: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "connector_id", f"native-{self.key.replace('_', '-')}")
        object.__setattr__(self, "env_key", f"{self.key.upper()}_CONFIG")
        object.__setattr__(self, "request_key", f"{self.key}_config")
        object.__setattr__(self, "request_json_key", f"{self.key}_config_json")
        if not self.stop_actions <= self.non_configurable_actions:
            raise ValueError(f"{self.key}: stop actions must be non-configurable")
        if self.stop_actions and self.stop_handler is None:
            raise ValueError(f"{self.key}: stop actions need the native handler that performs them")
        if self.non_configurable_actions & set(self.default_actions):
            raise ValueError(f"{self.key}: non-configurable actions cannot have policy defaults")
        enum_fields = dict(self.enum_fields or {})
        enum_fallbacks = dict(self.enum_fallbacks or {})
        if set(enum_fields) != set(enum_fallbacks):
            raise ValueError(f"{self.key}: every enum field needs exactly one safe fallback")
        for field_name, allowed in enum_fields.items():
            if not isinstance(allowed, tuple) or len(set(allowed)) != len(allowed):
                raise ValueError(
                    f"{self.key}: enum field {field_name} needs an ordered tuple of distinct choices"
                )
            if enum_fallbacks[field_name] not in allowed:
                raise ValueError(f"{self.key}: enum fallback for {field_name} is outside its set")
            if getattr(self.factory(), field_name) not in allowed:
                raise ValueError(f"{self.key}: enum default for {field_name} is outside its set")


SPECS: dict[str, _ConfigSpec] = {
    "computer_use": _ConfigSpec(
        key="computer_use",
        factory=ComputerUseConnectorConfig,
        default_actions=DEFAULT_COMPUTER_USE_DANGEROUS_ACTIONS,
        valid_actions=VALID_COMPUTER_USE_ACTIONS,
        bool_fields=("allow_sensitive_field_input", "allow_system_key_combos"),
        int_fields={"idle_timeout_seconds": (60, 3600)},
        # Access mode (grant | open, a value outside it is grant) and the
        # category tiers (the one tier vocabulary in its declared order; a
        # value outside it is deny): fail closed, never the value itself.
        enum_fields={
            "access_mode": COMPUTER_USE_ACCESS_MODES,
            **{field: COMPUTER_USE_APP_TIERS for field in CATEGORY_TIER_FIELDS},
        },
        enum_fallbacks={
            "access_mode": ACCESS_MODE_FALLBACK,
            **{field: CATEGORY_TIER_FALLBACK for field in CATEGORY_TIER_FIELDS},
        },
        tool_names=("computer_use",),
        non_configurable_actions=COMPUTER_USE_NON_CONFIGURABLE_ACTION_NAMES,
        stop_actions=COMPUTER_USE_STOP_ACTION_NAMES,
        stop_handler=COMPUTER_USE_STOP_HANDLER,
        public_policy_descriptor=True,
    ),
    "browser": _ConfigSpec(
        key="browser",
        factory=BrowserConnectorConfig,
        default_actions=DEFAULT_BROWSER_DANGEROUS_ACTIONS,
        valid_actions=VALID_BROWSER_ACTIONS,
        bool_fields=(
            "allow_script_execution",
            "require_visible_attachment",
            "allow_file_url_navigation",
            "allow_same_user_session_sharing",
            "allow_download_collection",
        ),
        list_fields={"allowed_runtimes": VALID_BROWSER_RUNTIMES},
        empty_list_means_none=frozenset({"allowed_runtimes"}),
        tool_names=("browser",),
    ),
    "assets": _ConfigSpec(
        key="assets",
        factory=AssetsConnectorConfig,
        default_actions=DEFAULT_ASSETS_DANGEROUS_ACTIONS,
        valid_actions=VALID_ASSETS_ACTIONS,
        bool_fields=("allow_runtime_asset_provision", "allow_media_perception"),
        int_fields={"max_bytes_per_source": (1024, 1024 * 1024 * 1024), "max_total_bytes": (1024, 4 * 1024 * 1024 * 1024)},
        tool_names=("assets", "perceive_multimodal"),
    ),
    "plan": _ConfigSpec(
        key="plan",
        factory=PlanConnectorConfig,
        default_actions=DEFAULT_PLAN_DANGEROUS_ACTIONS,
        valid_actions=VALID_PLAN_ACTIONS,
        bool_fields=("allow_goal_state",),
        int_fields={"max_steps": (1, 10000), "max_todos": (1, 10000)},
        list_fields={"allowed_scopes": VALID_PLAN_SCOPES},
        tool_names=("plan", "goal", "decision"),
    ),
    "session": _ConfigSpec(
        key="session",
        factory=SessionConnectorConfig,
        default_actions=DEFAULT_SESSION_DANGEROUS_ACTIONS,
        valid_actions=VALID_SESSION_ACTIONS,
        bool_fields=("allow_canonical_turn_transcript", "allow_metadata_json"),
        int_fields={"max_search_limit": (1, 1000), "max_context_window": (0, 20), "max_read_chars": (500, 200000)},
        list_fields={"allowed_session_scopes": VALID_SESSION_SCOPES, "allowed_include_tools": VALID_SESSION_INCLUDE_TOOLS},
        tool_names=("session", "search_session_history", "read_session_history", "read_long_input"),
    ),
    "trigger": _ConfigSpec(
        key="trigger",
        factory=TriggerConnectorConfig,
        default_actions=DEFAULT_TRIGGER_DANGEROUS_ACTIONS,
        valid_actions=VALID_TRIGGER_ACTIONS,
        bool_fields=("allow_schedule_triggers", "allow_webhook_triggers", "allow_event_bus_triggers"),
        int_fields={"max_invocations_cap": (1, 1000000)},
        list_fields={"allowed_trigger_types": VALID_TRIGGER_TYPES},
        tool_names=("self_trigger",),
    ),
    "corpus": _ConfigSpec(
        key="corpus",
        factory=CorpusConnectorConfig,
        default_actions=DEFAULT_CORPUS_DANGEROUS_ACTIONS,
        valid_actions=VALID_CORPUS_ACTIONS,
        bool_fields=("allow_overwrite", "allow_delete"),
        int_fields={"max_content_chars": (1, 1000000), "max_batch_paths": (1, 1000)},
        list_fields={"allowed_kinds": VALID_CORPUS_KINDS, "allowed_context_projections": VALID_CORPUS_PROJECTIONS},
        tool_names=("corpus", "corpus_list", "corpus_read", "corpus_write", "corpus_edit", "corpus_move", "corpus_delete", "corpus_context_projection", "corpus_audit", "corpus_bulk"),
    ),
    "skills": _ConfigSpec(
        key="skills",
        factory=SkillsConnectorConfig,
        default_actions=DEFAULT_SKILLS_DANGEROUS_ACTIONS,
        valid_actions=VALID_SKILLS_ACTIONS,
        bool_fields=("allow_full_catalog_search",),
        tool_names=("skill_search", "skill_manage", "invoke_skill"),
        public_policy_descriptor=True,
    ),
    "generate": _ConfigSpec(
        key="generate",
        factory=GenerateConnectorConfig,
        default_actions=DEFAULT_GENERATE_DANGEROUS_ACTIONS,
        valid_actions=VALID_GENERATE_ACTIONS,
        bool_fields=("allow_binding_mutation", "allow_task_mutation"),
        int_fields={"max_sources": (1, 1000)},
        list_fields={"allowed_scopes": VALID_GENERATE_SCOPES},
        string_fields=("preferred_binding_set",),
        tool_names=("generate",),
    ),
    "world": _ConfigSpec(
        key="world",
        factory=WorldConnectorConfig,
        default_actions=DEFAULT_WORLD_DANGEROUS_ACTIONS,
        valid_actions=VALID_WORLD_ACTIONS,
        bool_fields=("allow_binding_mutation", "allow_external_search", "allow_url_open"),
        list_fields={"allowed_scopes": VALID_WORLD_SCOPES},
        string_fields=("preferred_binding_set",),
        tool_names=("world",),
    ),
    "user": _ConfigSpec(
        key="user",
        factory=UserConnectorConfig,
        default_actions=_USER_PROFILE_ACTIONS,
        valid_actions=frozenset(_USER_PROFILE_ACTIONS),
        bool_fields=tuple(f"share_{name}" for name in USER_PROFILE_FIELDS),
        tool_names=("user_profile",),
        public_policy_descriptor=True,
    ),
    "admin": _ConfigSpec(
        key="admin",
        factory=AdminConnectorConfig,
        default_actions=DEFAULT_ADMIN_DANGEROUS_ACTIONS,
        valid_actions=VALID_ADMIN_ACTIONS,
        bool_fields=("allow_runtime_control", "allow_backend_logs"),
        tool_names=("admin",),
    ),
    "commons": _ConfigSpec(
        key="commons",
        factory=CommonsConnectorConfig,
        default_actions=DEFAULT_COMMONS_DANGEROUS_ACTIONS,
        valid_actions=VALID_COMMONS_ACTIONS,
        int_fields={"max_items": (1, 40)},
        tool_names=("commons",),
        public_policy_descriptor=True,
    ),
    "kait": _ConfigSpec(
        key="kait",
        factory=KaitConnectorConfig,
        default_actions=DEFAULT_KAIT_DANGEROUS_ACTIONS,
        valid_actions=VALID_KAIT_ACTIONS,
        int_fields={"max_read_chars": (500, 200000), "max_search_results": (1, 50)},
        list_fields={"allowed_surfaces": VALID_KAIT_SURFACES},
        tool_names=("kait_docs",),
        public_policy_descriptor=True,
    ),
}

_SPEC_BY_CONNECTOR_ID = {spec.connector_id: spec for spec in SPECS.values()}
_SPEC_BY_TOOL_NAME: dict[str, _ConfigSpec] = {}
for _spec in SPECS.values():
    for _tool_name in _spec.tool_names:
        _SPEC_BY_TOOL_NAME[_tool_name] = _spec


_POLICY_RESTRICTIVENESS = {"allow": 0, "ask": 1, "deny": 2}
# Read-only network observation; route/unroute interception stays a
# compatibility-shell capability that the public Tool Gate never admits.
_BROWSER_PUBLIC_NETWORK_KINDS = frozenset({"", "list", "response_body", "status"})
_PLAN_POLICY_ACTION_ALIASES = {
    "replace": "set",
    "show": "get",
    "status": "get",
    "create": "set",
    "add": "append",
    "add_steps": "append",
    "add_todo": "append",
    "todo_add": "append",
    "step": "update",
    "update_step": "update",
    "batch": "update",
    "batch_update": "update",
    "bulk_update": "update",
    "patch": "update",
    "edit": "update",
    "modify": "update",
    "todo_toggle": "update",
    "toggle_todo": "update",
    "complete_step": "progress",
    "advance": "progress",
    "goal_status": "goal",
    "reset": "clear",
}


def _canonicalize_policy_action(spec: _ConfigSpec, action: str | None) -> str | None:
    normalized = str(action or "").strip().lower().replace("-", "_")
    if not normalized:
        return None
    if spec.key == "browser":
        families = resolve_browser_action_policy_families(normalized)
        return families[0] if families else normalized
    if spec.key == "plan":
        return _PLAN_POLICY_ACTION_ALIASES.get(normalized, normalized)
    return normalized


def _merge_restrictive_policy(current: str | None, candidate: object) -> str:
    normalized = str(candidate or "").strip().lower()
    if normalized not in _POLICY_RESTRICTIVENESS:
        normalized = "ask"
    if current is None or _POLICY_RESTRICTIVENESS[normalized] > _POLICY_RESTRICTIVENESS[current]:
        return normalized
    return current


def _normalize_dangerous_actions(raw_value: object, spec: _ConfigSpec) -> dict[str, str]:
    raw_actions = _normalize_action_keys(raw_value)
    if spec.non_configurable_actions:
        # A saved row for a stop/observe action has no effect; drop it so no
        # stored value can look like it blocks a stop.
        raw_actions = {
            action: policy
            for action, policy in raw_actions.items()
            if action not in spec.non_configurable_actions
        }
    if spec.key != "plan":
        return normalize_action_policies(raw_actions, defaults=spec.default_actions)

    # Multiple legacy Plan keys can collapse into one canonical family. Keep the
    # most restrictive saved intent (deny > ask > allow), including conflicts
    # between an explicit canonical key and any legacy alias.
    migrated: dict[str, str] = {}
    for raw_action, raw_policy in raw_actions.items():
        canonical_action = _canonicalize_policy_action(spec, raw_action)
        if canonical_action not in spec.valid_actions:
            continue
        migrated[canonical_action] = _merge_restrictive_policy(
            migrated.get(canonical_action),
            raw_policy,
        )
    return normalize_action_policies(migrated, defaults=spec.default_actions)


def _coerce_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return default


def _coerce_int(value: object, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(parsed, maximum))


def _source_record(value: object) -> dict[str, object]:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return {}
        try:
            parsed = parse_json_value(raw)
        except Exception:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return dict(value) if isinstance(value, dict) else {}


def _normalize_action_keys(raw_value: object) -> dict[str, object]:
    if not isinstance(raw_value, dict):
        return {}
    normalized: dict[str, object] = {}
    for raw_key, raw_policy in raw_value.items():
        action = str(raw_key or "").strip().lower()
        if action:
            normalized[action] = raw_policy
    return normalized


def _is_explicit_empty_list_value(value: object) -> bool:
    """True when the saved value is present but carries no entry at all."""
    if isinstance(value, list):
        return not value
    if isinstance(value, str):
        return not value.strip()
    return False


def _normalize_list(
    value: object,
    *,
    default: list[str],
    valid_values: frozenset[str] | None,
    empty_means_none: bool = False,
) -> list[str]:
    raw_values = (
        value.splitlines() if isinstance(value, str) and "\n" in value
        else value.split(",") if isinstance(value, str)
        else value if isinstance(value, list)
        else default
    )
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_values:
        text = str(item or "").strip()
        if valid_values is not None:
            text = text.lower()
            if text not in valid_values:
                continue
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    if normalized:
        return normalized
    if empty_means_none and _is_explicit_empty_list_value(value):
        # Explicit "block everything". Absent, null, and unparsable values keep
        # falling back to the typed default so an unset key still means default.
        return []
    return list(default)


def _normalize_enum(
    value: object,
    *,
    default: str,
    allowed: tuple[str, ...],
    fallback: str,
) -> str:
    """Closed choice: absent keeps the default, anything unknown fails closed."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if not isinstance(value, str):
        return fallback
    normalized = value.strip().lower()
    return normalized if normalized in allowed else fallback


def _parse_by_spec(value: object, spec: _ConfigSpec) -> PolicyConfig:
    source = _source_record(value)
    default_config = spec.factory()
    payload = asdict(default_config)
    payload["enabled"] = _coerce_bool(source.get("enabled"), bool(getattr(default_config, "enabled", True)))
    payload["dangerous_actions"] = _normalize_dangerous_actions(
        source.get("dangerous_actions"),
        spec,
    )

    for field_name in spec.bool_fields:
        payload[field_name] = _coerce_bool(source.get(field_name), bool(getattr(default_config, field_name)))

    for field_name, bounds in (spec.int_fields or {}).items():
        minimum, maximum = bounds
        payload[field_name] = _coerce_int(source.get(field_name), int(getattr(default_config, field_name)), minimum, maximum)

    for field_name, valid_values in (spec.list_fields or {}).items():
        payload[field_name] = _normalize_list(
            source.get(field_name),
            default=list(getattr(default_config, field_name)),
            valid_values=valid_values,
            empty_means_none=field_name in spec.empty_list_means_none,
        )

    for field_name, allowed_values in (spec.enum_fields or {}).items():
        payload[field_name] = _normalize_enum(
            source.get(field_name),
            default=str(getattr(default_config, field_name)),
            allowed=allowed_values,
            fallback=(spec.enum_fallbacks or {})[field_name],
        )

    for field_name in spec.string_fields:
        raw_value = source.get(field_name, getattr(default_config, field_name))
        normalized = str(raw_value or "").strip()
        if normalized:
            if len(normalized) > 255 or any(character.isspace() for character in normalized):
                raise ValueError(f"{field_name} must be a binding-set name without whitespace")
        payload[field_name] = normalized

    return spec.factory().__class__(**payload)  # type: ignore[call-arg]


def _parse_config_by_key(key: str, value: object) -> PolicyConfig:
    return _parse_by_spec(value, SPECS[key])


async def _load_config_by_key(
    key: str,
    context: dict[str, object] | None = None,
    *,
    require_usable_user_store: bool = False,
) -> PolicyConfig:
    spec = SPECS[key]
    context = _merge_tool_execution_context(context)

    if spec.request_key in context:
        return _parse_by_spec(context.get(spec.request_key), spec)
    if spec.request_json_key in context:
        return _parse_by_spec(context.get(spec.request_json_key), spec)

    cached_value = get_cached_user_env_value(context, spec.env_key)
    if cached_value:
        return _parse_by_spec(cached_value, spec)

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))
    if db is not None and user_id is not None and is_db_session_usable(db):
        try:
            from kait_os_main.services.system.user_env_service import get_user_env_service

            raw = await get_user_env_service().get_env(db=db, user_id=user_id, key=spec.env_key)
            if raw:
                return _parse_by_spec(raw, spec)
        except Exception:
            # A valid user-scoped DB context is the policy authority. Falling
            # back to process defaults could silently broaden a restrictive policy.
            raise
    elif db is not None and user_id is not None and require_usable_user_store:
        # The user's store exists for this call but cannot be read (rollback
        # required). A snapshot that must not widen the owner's policy refuses
        # instead of reading process env or typed defaults.
        raise RuntimeError(f"{spec.env_key.lower()}.user_store_unusable")

    env_value = os.getenv(spec.env_key)
    if env_value:
        return _parse_by_spec(env_value, spec)
    return spec.factory()


def _load_config_by_key_sync(key: str, context: dict[str, object] | None = None) -> PolicyConfig:
    spec = SPECS[key]
    context = _merge_tool_execution_context(context)
    if spec.request_key in context:
        return _parse_by_spec(context.get(spec.request_key), spec)
    if spec.request_json_key in context:
        return _parse_by_spec(context.get(spec.request_json_key), spec)
    cached_value = get_cached_user_env_value(context, spec.env_key)
    if cached_value:
        return _parse_by_spec(cached_value, spec)
    env_value = os.getenv(spec.env_key)
    if env_value:
        return _parse_by_spec(env_value, spec)
    return spec.factory()


def _policy_families_for_action(spec: _ConfigSpec, action: str | None) -> tuple[str, ...]:
    if spec.key == "browser":
        return resolve_browser_action_policy_families(action)
    normalized_action = _canonicalize_policy_action(spec, action)
    return (normalized_action,) if normalized_action else ()


def _resolve_policy_for_action(
    config: PolicyConfig | None,
    action: str | None,
    spec: _ConfigSpec,
) -> tuple[str, str | None]:
    """Return ``(policy, deciding_family)``; the family is None when unresolvable."""
    if config is None:
        config = spec.factory()
    if not bool(getattr(config, "enabled", True)):
        return "deny", None
    families = _policy_families_for_action(spec, action)
    if not families or any(family not in spec.valid_actions for family in families):
        return "deny", None
    policies = normalize_action_policies(
        getattr(config, "dangerous_actions", None),
        defaults=spec.default_actions,
    )
    def restrictiveness(policy: str) -> int:
        return _POLICY_RESTRICTIVENESS.get(policy, _POLICY_RESTRICTIVENESS["deny"])

    decided_family = families[0]
    decided_policy = policies.get(decided_family, "deny")
    for family in families[1:]:
        policy = policies.get(family, "deny")
        if restrictiveness(policy) > restrictiveness(decided_policy):
            decided_policy, decided_family = policy, family
    return decided_policy, decided_family


def _policy_for_action(config: PolicyConfig | None, action: str, spec: _ConfigSpec) -> str:
    return _resolve_policy_for_action(config, action, spec)[0]


def _policy_to_decision(policy: str, *, reason_prefix: str) -> dict[str, object]:
    normalized = str(policy or "").strip().lower()
    if normalized == "deny":
        return {"deny": True, "deny_reason": reason_prefix}
    if normalized == "ask":
        return {"require_approval": True, "require_reason": reason_prefix}
    if normalized == "allow":
        return {"allow": True, "allow_reason": f"{reason_prefix}=allow"}
    return {}


def _deny(reason: str, **extra: object) -> dict[str, object]:
    payload: dict[str, object] = {"deny": True, "deny_reason": reason}
    detail = {key: value for key, value in extra.items() if value is not None}
    if detail:
        payload["deny_detail"] = reason
        payload["native_connector_policy_detail"] = detail
        requested, maximum = detail.get("requested"), detail.get("maximum")
        if isinstance(requested, int) and isinstance(maximum, int):
            field = reason.rsplit(".", 1)[-1]
            payload["deny_detail"] = (
                f"{reason}: requested={requested} bytes exceeds maximum={maximum} bytes; "
                f"retry with {field} <= {maximum}"
            )
    return payload


def _split_action_tool_name(normalized_tool_name: str) -> tuple[str, str | None]:
    base_name, separator, action_suffix = normalized_tool_name.partition(".")
    if not separator:
        return normalized_tool_name, None
    normalized_action = action_suffix.strip().lower().replace("-", "_")
    return base_name, normalized_action or None


def _spec_for_manual(tool_name: str | None, manual: Mapping[str, object] | None) -> _ConfigSpec | None:
    manual_map: Mapping[str, object] = manual or {}
    normalized_tool_name = str(tool_name or manual_map.get("name") or "").strip().lower()
    base_tool_name, _action_suffix = _split_action_tool_name(normalized_tool_name)
    metadata_value = manual_map.get("metadata")
    metadata = metadata_value if isinstance(metadata_value, Mapping) else {}
    connector_id = str(metadata.get("connector_id") or "").strip()
    if connector_id in _SPEC_BY_CONNECTOR_ID:
        return _SPEC_BY_CONNECTOR_ID[connector_id]
    if normalized_tool_name in _SPEC_BY_TOOL_NAME:
        return _SPEC_BY_TOOL_NAME[normalized_tool_name]
    if base_tool_name in _SPEC_BY_TOOL_NAME:
        return _SPEC_BY_TOOL_NAME[base_tool_name]
    category = str(manual_map.get("category") or manual_map.get("_category") or "").strip().lower()
    if category in {"admin", "browser", "assets", "generate", "world"}:
        return SPECS[category]
    if category.startswith("self_trigger"):
        return SPECS["trigger"]
    if category.startswith("ai_os_runtime/history"):
        return SPECS["session"]
    if category.startswith("ai_os_runtime/planning"):
        return SPECS["plan"]
    if category.startswith("ai_builder/corpus_manager"):
        return SPECS["corpus"]
    return None


def _resolve_action(spec: _ConfigSpec, tool_name: str, tool_args: dict[str, object] | None) -> str | None:
    args = tool_args if isinstance(tool_args, dict) else {}
    normalized_tool_name = str(tool_name or "").strip().lower()
    base_tool_name, action_suffix = _split_action_tool_name(normalized_tool_name)
    raw_action = args.get("action")

    # The standalone public goal/decision tools share PLAN_CONFIG, but their
    # lifecycle verbs are governed by the hidden compatibility umbrella key.
    if spec.key == "plan" and base_tool_name in {"goal", "decision"}:
        return base_tool_name

    if raw_action is not None:
        if not isinstance(raw_action, str) or raw_action.strip():
            return _canonicalize_policy_action(spec, str(raw_action))
    if action_suffix and base_tool_name in _SPEC_BY_TOOL_NAME:
        return _canonicalize_policy_action(spec, action_suffix)

    if spec.key == "user" and base_tool_name == "user_profile":
        return "read"
    if spec.key == "assets" and normalized_tool_name == "perceive_multimodal":
        return "perceive"
    if spec.key == "session":
        if normalized_tool_name == "search_session_history":
            return "search_history"
        if normalized_tool_name in {"read_session_history", "read_long_input"}:
            return "read_history"
        return "get_current" if not args else None
    if spec.key == "corpus" and normalized_tool_name.startswith("corpus_"):
        suffix = normalized_tool_name.removeprefix("corpus_")
        if suffix == "edit":
            return "patch"
        if suffix in spec.valid_actions:
            return suffix
    if spec.key == "admin":
        compatibility_actions = {
            "admin_runtime_control": "health_check",
            "admin_backend_logs": "backend_logs",
            "admin_api_catalog": "api_catalog",
            "admin_api_schema": "api_schema",
            "admin_api_probe": "api_probe",
        }
        if normalized_tool_name in compatibility_actions:
            return compatibility_actions[normalized_tool_name]
    return None


def _requested_browser_action_name(tool_name: str, tool_args: dict[str, object] | None) -> str | None:
    """Raw browser action name, resolved with the same precedence as ``_resolve_action``.

    Policy families are keyed by the public action (``tab_new`` belongs to both
    ``tabs`` and ``navigate``), so the gate must not collapse it to one family first.
    """
    raw_action = (tool_args if isinstance(tool_args, dict) else {}).get("action")
    if raw_action is not None and (not isinstance(raw_action, str) or raw_action.strip()):
        return str(raw_action)
    _base_tool_name, action_suffix = _split_action_tool_name(str(tool_name or "").strip().lower())
    return action_suffix


def _has_explicit_nonempty_action(tool_args: dict[str, object] | None) -> bool:
    if not isinstance(tool_args, dict) or "action" not in tool_args:
        return False
    raw_action = tool_args.get("action")
    if isinstance(raw_action, str):
        return bool(raw_action.strip())
    return raw_action is not None


def _int_from_nested(*values: object) -> int | None:
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _is_file_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return urlsplit(value.strip()).scheme.lower() == "file"
    except ValueError:
        return False


def _browser_file_url_navigation_requested(tool_args: dict[str, object]) -> str | None:
    candidates: list[object] = [tool_args.get("url")]
    for nested_key in ("request", "params", "target"):
        nested = _as_dict(tool_args.get(nested_key))
        candidates.append(nested.get("url"))
    for raw_step in _as_list(tool_args.get("steps")):
        if not isinstance(raw_step, dict):
            continue
        candidates.append(raw_step.get("url"))
        nested_request = _as_dict(raw_step.get("request"))
        candidates.append(nested_request.get("url"))
        nested_params = _as_dict(raw_step.get("params"))
        candidates.append(nested_params.get("url"))
    for candidate in candidates:
        if _is_file_url(candidate):
            return str(candidate).strip()
    return None


def _browser_element_capture_requested(tool_args: dict[str, object]) -> bool:
    """``screenshot`` with an element named on it scrolls the page to reach it.

    Scrolling is page input, so a saved deny/ask on the ``act`` family has to
    cover this capture too - on a user_chrome session it moves the owner's real
    tab. The most restrictive of the two families wins, exactly like a sequence.
    """

    for container in (tool_args, _as_dict(tool_args.get("request")), _as_dict(tool_args.get("params"))):
        if any(container.get(field) for field in ("ref", "selector", "target")):
            return True
    return False


def _browser_sequence_raw_steps(tool_args: dict[str, object]) -> list[object] | None:
    for container in (tool_args, _as_dict(tool_args.get("request")), _as_dict(tool_args.get("params"))):
        steps = container.get("steps")
        if isinstance(steps, list):
            return steps
    return None


def _browser_sequence_step_payload(raw_step: object) -> dict[str, object] | None:
    if not isinstance(raw_step, dict):
        return None
    nested_request = raw_step.get("request")
    return nested_request if isinstance(nested_request, dict) else raw_step


def _browser_sequence_step_action(raw_step: object) -> str | None:
    """Resolve a step exactly like the dispatcher (shared contract owner)."""
    payload = _browser_sequence_step_payload(raw_step)
    if payload is None:
        return None
    step_kind = resolve_browser_sequence_step_kind(payload)
    return normalize_browser_action_name(step_kind) if step_kind else None


def _browser_script_execution_requested(tool_args: dict[str, object], requested_action: str, kind: str) -> bool:
    if bool(tool_args.get("script") or tool_args.get("fn")) or kind == "evaluate" or requested_action == "evaluate":
        return True
    for raw_step in _browser_sequence_raw_steps(tool_args) or []:
        payload = _browser_sequence_step_payload(raw_step)
        if payload is None:
            continue
        if bool(payload.get("script") or payload.get("fn")) or _browser_sequence_step_action(raw_step) == "evaluate":
            return True
    return False


def _feature_policy(
    spec: _ConfigSpec,
    config: PolicyConfig,
    action: str | None,
    tool_args: dict[str, object],
    *,
    subject: str | None = None,
) -> dict[str, object]:
    if spec.key == "browser":
        kind = str(tool_args.get("kind") or "").strip().lower()
        requested_action = str(tool_args.get("action") or "").strip().lower().replace("-", "_")
        runtime_denial = browser_allowed_runtimes_denial(
            getattr(config, "allowed_runtimes", None), subject or action, tool_args
        )
        if runtime_denial is not None:
            return _deny("browser_config.allowed_runtimes", **runtime_denial)
        if not getattr(config, "allow_download_collection", True) and action == "asset_capture":
            if requested_action == "download" or kind == "click_and_collect_download" or bool(tool_args.get("allow_download_click")):
                return _deny("browser_config.allow_download_collection=false", kind=kind or requested_action)
        if requested_action == "network":
            for network_kind in (
                kind,
                str(_as_dict(tool_args.get("request")).get("kind") or "").strip().lower(),
                str(_as_dict(tool_args.get("params")).get("kind") or "").strip().lower(),
            ):
                if network_kind not in _BROWSER_PUBLIC_NETWORK_KINDS:
                    return _deny("browser_config.network.read_only", kind=network_kind)
        if not getattr(config, "allow_file_url_navigation", True):
            file_url = _browser_file_url_navigation_requested(tool_args)
            if file_url is not None:
                return _deny("browser_config.allow_file_url_navigation=false", url=file_url)
        script_requested = _browser_script_execution_requested(tool_args, requested_action, kind)
        if not getattr(config, "allow_script_execution", True) and script_requested:
            return _deny("browser_config.allow_script_execution=false", kind=kind or None)

    if spec.key == "assets":
        if action == "perceive" and not getattr(config, "allow_media_perception", True):
            return _deny("assets_config.allow_media_perception=false")
        if action == "provision" and not getattr(config, "allow_runtime_asset_provision", True):
            return _deny("assets_config.allow_runtime_asset_provision=false")
        # max_bytes_per_source / max_total_bytes are perceive-only arguments
        # (see AssetsService._ALLOWED_FIELDS_BY_ACTION). Checking them for other
        # actions told callers to "retry with max_bytes_per_source <= ..." on a
        # call that cannot accept the field and is bounded by MAX_ASSET_BYTES
        # (50 MiB) instead (measured 2026-12-28: materialize reported 50 MiB and
        # the guard reported 25 MiB for the same call).
        if action == "perceive":
            for field in ("max_bytes_per_source", "max_total_bytes"):
                requested = _int_from_nested(tool_args.get(field))
                maximum = getattr(config, field, requested)
                if requested is not None and requested > maximum:
                    return _deny(f"assets_config.{field}", requested=requested, maximum=maximum)

    if spec.key == "plan":
        scope = str(tool_args.get("scope") or "session").strip().lower()
        if scope == "ai_instance":
            scope = "ai"
        if scope not in set(getattr(config, "allowed_scopes", [])):
            return _deny("plan_config.allowed_scopes", scope=scope)
        if action == "goal" and not getattr(config, "allow_goal_state", True):
            return _deny("plan_config.allow_goal_state=false")
        steps = _as_list(tool_args.get("steps"))
        if steps and len(steps) > getattr(config, "max_steps", len(steps)):
            return _deny("plan_config.max_steps", requested=len(steps))
        todos = _as_list(tool_args.get("todos"))
        if todos and len(todos) > getattr(config, "max_todos", len(todos)):
            return _deny("plan_config.max_todos", requested=len(todos))

    if spec.key == "session":
        filters = _as_dict(tool_args.get("filter"))
        options = _as_dict(tool_args.get("options"))
        session_scope = str(filters.get("session_scope") or tool_args.get("session_scope") or "current_session").strip().lower()
        if session_scope and session_scope not in set(getattr(config, "allowed_session_scopes", [])):
            return _deny("session_config.allowed_session_scopes", session_scope=session_scope)
        limit_value = _int_from_nested(options.get("limit"), tool_args.get("limit"))
        if limit_value is not None and limit_value > getattr(config, "max_search_limit", limit_value):
            return _deny("session_config.max_search_limit", requested=limit_value)
        context_window = _int_from_nested(options.get("context_window"), tool_args.get("context_window"))
        if context_window is not None and context_window > getattr(config, "max_context_window", context_window):
            return _deny("session_config.max_context_window", requested=context_window)
        max_chars = _int_from_nested(options.get("max_chars"), tool_args.get("max_chars"))
        if max_chars is not None and max_chars > getattr(config, "max_read_chars", max_chars):
            return _deny("session_config.max_read_chars", requested=max_chars)
        include_tools = str(options.get("include_tools") or tool_args.get("include_tools") or "").strip().lower()
        if include_tools and include_tools not in set(getattr(config, "allowed_include_tools", [])):
            return _deny("session_config.allowed_include_tools", include_tools=include_tools)
        if bool(options.get("include_canonical_turn_transcript") or tool_args.get("include_canonical_turn_transcript")) and not getattr(config, "allow_canonical_turn_transcript", True):
            return _deny("session_config.allow_canonical_turn_transcript=false")
        if bool(options.get("include_metadata") or tool_args.get("include_metadata")) and not getattr(config, "allow_metadata_json", True):
            return _deny("session_config.allow_metadata_json=false")

    if spec.key == "trigger":
        config_payload = _as_dict(tool_args.get("config"))
        trigger_type = str(tool_args.get("trigger_type") or tool_args.get("type") or config_payload.get("type") or config_payload.get("trigger_type") or "").strip().lower()
        if trigger_type == "manual":
            trigger_type = "api"
        if trigger_type and trigger_type not in set(getattr(config, "allowed_trigger_types", [])):
            return _deny("trigger_config.allowed_trigger_types", trigger_type=trigger_type)
        if trigger_type == "schedule" and not getattr(config, "allow_schedule_triggers", True):
            return _deny("trigger_config.allow_schedule_triggers=false")
        if trigger_type == "webhook" and not getattr(config, "allow_webhook_triggers", True):
            return _deny("trigger_config.allow_webhook_triggers=false")
        if trigger_type == "event_bus" and not getattr(config, "allow_event_bus_triggers", True):
            return _deny("trigger_config.allow_event_bus_triggers=false")
        max_invocations = _int_from_nested(tool_args.get("max_invocations"), config_payload.get("max_invocations"))
        if max_invocations is not None and max_invocations > getattr(config, "max_invocations_cap", max_invocations):
            return _deny("trigger_config.max_invocations_cap", requested=max_invocations)

    if spec.key == "corpus":
        kind = str(tool_args.get("kind") or "").strip().lower()
        if kind and kind not in set(getattr(config, "allowed_kinds", [])):
            return _deny("corpus_config.allowed_kinds", kind=kind)
        projection = str(tool_args.get("context_projection") or "").strip().lower()
        if projection and projection not in set(getattr(config, "allowed_context_projections", [])):
            return _deny("corpus_config.allowed_context_projections", context_projection=projection)
        if action == "delete" and not getattr(config, "allow_delete", True):
            return _deny("corpus_config.allow_delete=false")
        if bool(tool_args.get("overwrite")) and not getattr(config, "allow_overwrite", True):
            return _deny("corpus_config.allow_overwrite=false")
        content = tool_args.get("content")
        if isinstance(content, str) and len(content) > getattr(config, "max_content_chars", len(content)):
            return _deny("corpus_config.max_content_chars", requested=len(content))
        paths = _as_list(tool_args.get("paths"))
        if paths and len(paths) > getattr(config, "max_batch_paths", len(paths)):
            return _deny("corpus_config.max_batch_paths", requested=len(paths))

    if spec.key == "generate":
        scope = str(tool_args.get("scope") or "").strip().lower()
        if scope and scope not in set(getattr(config, "allowed_scopes", [])):
            return _deny("generate_config.allowed_scopes", scope=scope)
        if action in {"upsert_binding_set", "delete_binding_set", "activate_binding_set"} and not getattr(config, "allow_binding_mutation", True):
            return _deny("generate_config.allow_binding_mutation=false")
        if action in {"mark_task_seen", "cancel_task", "retry_task"} and not getattr(config, "allow_task_mutation", True):
            return _deny("generate_config.allow_task_mutation=false")
        sources = _as_list(tool_args.get("sources"))
        if sources and len(sources) > getattr(config, "max_sources", len(sources)):
            return _deny("generate_config.max_sources", requested=len(sources))

    if spec.key == "world":
        scope = str(tool_args.get("scope") or "").strip().lower()
        if scope and scope not in set(getattr(config, "allowed_scopes", [])):
            return _deny("world_config.allowed_scopes", scope=scope)
        if action in {"upsert_binding_set", "delete_binding_set", "activate_binding_set"} and not getattr(config, "allow_binding_mutation", True):
            return _deny("world_config.allow_binding_mutation=false")
        if action in {"search", "image_search"} and not getattr(config, "allow_external_search", True):
            return _deny("world_config.allow_external_search=false")
        if action == "open" and not getattr(config, "allow_url_open", True):
            return _deny("world_config.allow_url_open=false")

    if spec.key == "admin":
        if action in {
            "runtime_refresh",
            "process_restart",
            "restart_status",
            "emergency_stop_all",
            "resume_messenger_ingress",
            "resume_interrupted_execution",
        } and not getattr(config, "allow_runtime_control", True):
            return _deny("admin_config.allow_runtime_control=false")

        if action == "backend_logs" and not getattr(config, "allow_backend_logs", True):
            return _deny("admin_config.allow_backend_logs=false")

    return {}


async def resolve_native_connector_tool_policy(
    *,
    tool_name: str,
    tool_args: dict[str, object],
    context: dict[str, object],
    manual: Mapping[str, object] | None = None,
) -> dict[str, object]:
    spec = _spec_for_manual(tool_name, manual)
    if spec is None:
        return {}
    # The contracts' whole rule, manual identity included: only the manual
    # bound to the connector's native stop handler gets the pre-allow. A
    # lookalike (another provider, its own code, a copied name or metadata,
    # no manual) takes the ordinary config path below.
    stop_action = resolve_native_connector_stop_action(
        tool_name=tool_name,
        tool_args=tool_args,
        manual=manual,
    )
    if stop_action is not None:
        # Decided before the policy store is read: neither the enabled
        # switch, a saved row nor an unavailable store may hold a stop.
        return {
            "allow": True,
            "allow_reason": f"{spec.key}.{stop_action}=stop_always_allowed",
        }
    if spec.key == "user":
        try:
            config = await load_user_connector_config(context.get("db"), context.get("user_id"))
        except Exception:
            return _deny("user_config.policy_unavailable")
    else:
        config = await _load_config_by_key(spec.key, context)
    if not bool(getattr(config, "enabled", True)):
        return _deny(f"{spec.env_key.lower()}.enabled=false")

    action = _resolve_action(spec, tool_name, tool_args)
    if not action:
        if _has_explicit_nonempty_action(tool_args):
            return _deny(
                f"{spec.env_key.lower()}.dangerous_actions.unknown_action",
                action=str(tool_args.get("action"))[:128],
                tool_name=str(tool_name or "").strip().lower() or None,
            )
        return {}
    action = action.strip().lower()
    if action in spec.non_configurable_actions:
        return {
            "allow": True,
            "allow_reason": f"{spec.key}.{action}=required_runtime_observation",
        }
    if action not in spec.valid_actions:
        return _deny(
            f"{spec.env_key.lower()}.dangerous_actions.unknown_action",
            action=action,
            tool_name=str(tool_name or "").strip().lower() or None,
        )

    policy_subject = _requested_browser_action_name(tool_name, tool_args) if spec.key == "browser" else action
    action_policy, deciding_family = _resolve_policy_for_action(config, policy_subject, spec)
    if (
        spec.key == "browser"
        and policy_subject == "screenshot"
        and _browser_element_capture_requested(tool_args if isinstance(tool_args, dict) else {})
    ):
        act_policy, act_family = _resolve_policy_for_action(config, "act", spec)
        if act_family is None:
            return _deny("browser_config.dangerous_actions.unknown_action", action="act")
        if _POLICY_RESTRICTIVENESS.get(act_policy, _POLICY_RESTRICTIVENESS["deny"]) > _POLICY_RESTRICTIVENESS.get(
            action_policy, _POLICY_RESTRICTIVENESS["deny"]
        ):
            action_policy, deciding_family = act_policy, act_family
    action_decision = _policy_to_decision(
        action_policy,
        reason_prefix=f"{spec.env_key.lower()}.dangerous_actions.{deciding_family or action}",
    )
    if action_decision.get("deny") is True:
        return action_decision

    browser_sequence_ask: dict[str, object] | None = None
    if spec.key == "browser" and action == "sequence":
        # Same invariant as computer_use: a batch grant cannot bypass a saved
        # deny/ask for any child step, and an unrecognized step fails closed.
        sequence_args = tool_args if isinstance(tool_args, dict) else {}
        for index, raw_step in enumerate(_browser_sequence_raw_steps(sequence_args) or []):
            step_action = _browser_sequence_step_action(raw_step)
            if step_action is None:
                return _deny("browser_config.sequence.invalid_step", step_index=index)
            step_policy, step_family = _resolve_policy_for_action(config, step_action, spec)
            if step_family is None:
                return _deny(
                    "browser_config.dangerous_actions.unknown_action",
                    action=step_action[:128],
                    step_index=index,
                )
            child = _policy_to_decision(step_policy, reason_prefix=f"browser_config.dangerous_actions.{step_family}")
            if child.get("deny"):
                return child
            if child.get("require_approval") and browser_sequence_ask is None:
                browser_sequence_ask = child
        if browser_sequence_ask is None and action_decision.get("require_approval"):
            browser_sequence_ask = action_decision

    if spec.key == "computer_use" and action == "sequence":
        # A batch grant cannot bypass a user's deny/ask for any child action.
        # The shared Tool Gate approves the WHOLE exact sequence once.
        try:
            batch = validate_computer_use_request("sequence", {k: v for k, v in tool_args.items() if k != "action"})
        except (TypeError, ValueError):
            return _deny("computer_use.sequence.invalid_contract")
        ask = action_decision if action_decision.get("require_approval") else None
        for step in batch.steps:
            if step.action.value in spec.non_configurable_actions:
                continue  # release children are stops: never a policy row
            child = _policy_to_decision(_policy_for_action(config, step.action.value, spec),
                reason_prefix=f"computer_use_config.dangerous_actions.{step.action.value}")
            if child.get("deny"):
                return child
            if child.get("require_approval"):
                ask = child
        if ask is not None:
            return ask

    feature_decision = _feature_policy(
        spec, config, action, tool_args if isinstance(tool_args, dict) else {}, subject=policy_subject
    )
    if feature_decision.get("deny") is True:
        return feature_decision

    return browser_sequence_ask or action_decision


def should_hide_native_connector_manual(
    manual: Mapping[str, object] | None,
    *,
    tool_name: str | None = None,
    context: dict[str, object] | None = None,
) -> bool:
    spec = _spec_for_manual(tool_name, manual)
    if spec is None:
        return False
    config = _load_config_by_key_sync(spec.key, context)
    if not bool(getattr(config, "enabled", True)):
        return True

    resolved_tool_name = str(tool_name or (manual or {}).get("name") or "").strip().lower()
    static_action = _resolve_action(spec, resolved_tool_name, {})
    if static_action and static_action in spec.valid_actions:
        return _policy_for_action(config, static_action, spec) == "deny"

    return _every_action_denied(spec, config)


def _every_action_denied(spec: _ConfigSpec, config: PolicyConfig) -> bool:
    policies = normalize_action_policies(getattr(config, "dangerous_actions", None), defaults=spec.default_actions)
    return all(policies.get(action, "deny") == "deny" for action in spec.valid_actions)


def resolve_native_connector_stop_action(
    *,
    tool_name: str | None,
    tool_args: dict[str, object] | None,
    manual: Mapping[str, object] | None,
) -> str | None:
    """Exact stop action when this request is a native connector stop, else None.

    A stop only ends or releases the caller's own session, so the connector
    gate allows it before reading the policy store and the executor's approval
    layers admit it unconditionally. Both use this one rule, the contracts' one
    (``kait_os_main.contracts.computer_use.stop``): the spec comes from the
    manual itself, never from the caller's tool name; only an exact stop in
    the ``action`` argument on the manual's own name counts; only the manual
    bound to the connector's native stop handler qualifies.
    """
    if not isinstance(manual, Mapping):
        return None
    spec = _spec_for_manual(str(manual.get("name") or ""), manual)
    if spec is None or not spec.stop_actions or spec.stop_handler is None:
        return None
    return resolve_native_stop_action(
        tool_name=tool_name,
        tool_args=tool_args,
        manual=manual,
        connector_id=spec.connector_id,
        tool_names=spec.tool_names,
        handler=spec.stop_handler,
        stop_actions=spec.stop_actions,
    )


def native_connector_stop_handler(connector_id: str | None) -> tuple[str, str] | None:
    """(module, function) whose manual may carry a connector's stop exemption."""
    spec = _SPEC_BY_CONNECTOR_ID.get(str(connector_id or "").strip())
    return spec.stop_handler if spec is not None else None


def native_connector_non_configurable_actions(
    connector_id: str | None,
    domain: str | None = None,
) -> frozenset[str]:
    """Actions that are never allow/ask/deny rows for this connector (config spec owned)."""
    spec = _SPEC_BY_CONNECTOR_ID.get(str(connector_id or "").strip())
    if spec is None or (domain is not None and str(domain) != spec.key):
        return frozenset()
    return spec.non_configurable_actions


def native_connector_config_hides_session_tool(env_key: str | None, value: object) -> str | None:
    """Connector id whose session-owning tool a saved config value hides, else None.

    Only connectors with stop actions own sessions. A value that turns such a
    connector off (``enabled=false``) or denies every configurable action hides
    its tool from the model, which then cannot send a stop: the caller ends the
    sessions instead of leaving them to idle end.
    """
    normalized_key = str(env_key or "").strip()
    spec = next((item for item in SPECS.values() if item.env_key == normalized_key), None)
    if spec is None or not spec.stop_actions:
        return None
    try:
        config = _parse_by_spec(value, spec)
    except Exception:
        return None
    if not bool(getattr(config, "enabled", True)) or _every_action_denied(spec, config):
        return spec.connector_id
    return None


NATIVE_POLICY_DESCRIPTOR_VERSION = 1


def describe_native_connector_policy(connector_id: str | None) -> dict[str, object] | None:
    """Public, secret-free description of one connector's policy config.

    Built from the same spec the parser and the Tool Gate use, so a settings UI
    never keeps its own action list: ``actions`` are the allow/ask/deny rows in
    display order, ``non_configurable_actions`` are never rows (the parser drops
    them), and ``fields`` are the typed feature fields with their bounds.
    Returns None for connectors that have not opted in.
    """
    spec = _SPEC_BY_CONNECTOR_ID.get(str(connector_id or "").strip())
    if spec is None:
        return None
    return describe_native_connector_spec(spec)


def describe_native_connector_spec(spec: _ConfigSpec) -> dict[str, object] | None:
    """The descriptor for one spec; enum choices keep their declared order."""
    if not spec.public_policy_descriptor:
        return None
    defaults = spec.factory()
    fields: list[dict[str, object]] = []
    for field_name in spec.bool_fields:
        fields.append({"key": field_name, "kind": "boolean", "default": bool(getattr(defaults, field_name))})
    for field_name, (minimum, maximum) in (spec.int_fields or {}).items():
        fields.append({
            "key": field_name, "kind": "integer", "default": int(getattr(defaults, field_name)),
            "min": minimum, "max": maximum,
        })
    for field_name, allowed in (spec.list_fields or {}).items():
        entry: dict[str, object] = {
            "key": field_name, "kind": "stringList", "default": list(getattr(defaults, field_name)),
        }
        if allowed is not None:
            entry["allowed_values"] = sorted(allowed)
        if field_name in spec.empty_list_means_none:
            entry["empty_means_none"] = True
        fields.append(entry)
    for field_name, allowed in (spec.enum_fields or {}).items():
        fields.append({
            "key": field_name, "kind": "enum", "default": str(getattr(defaults, field_name)),
            "allowed_values": list(allowed), "fallback": (spec.enum_fallbacks or {})[field_name],
        })
    for field_name in spec.string_fields:
        fields.append({"key": field_name, "kind": "string", "default": str(getattr(defaults, field_name))})
    return {
        "contract_version": NATIVE_POLICY_DESCRIPTOR_VERSION,
        "connector_id": spec.connector_id,
        "config_key": spec.env_key,
        "enabled_default": bool(getattr(defaults, "enabled", True)),
        "policy_values": ["allow", "ask", "deny"],
        "actions": [
            {"action": action, "default": policy} for action, policy in spec.default_actions.items()
        ],
        "non_configurable_actions": sorted(spec.non_configurable_actions),
        "stop_actions": sorted(spec.stop_actions),
        "fields": fields,
    }


# Individual public parse/load/policy wrappers keep the facade explicit and make
# provider ownership easy to grep from tests and architecture docs.
def parse_computer_use_config(value: object) -> ComputerUseConnectorConfig:
    return _parse_config_by_key("computer_use", value)  # type: ignore[return-value]


async def load_computer_use_config(
    context: dict[str, object] | None = None,
    *,
    require_usable_user_store: bool = False,
) -> ComputerUseConnectorConfig:
    """Same loader and precedence as the Tool Gate.

    ``require_usable_user_store`` is for the per-call authority snapshot: when
    the call carries a user DB session that cannot be read, raise instead of
    falling back to process env/typed defaults (the snapshot then stays absent
    and the authority refuses with ``policy_unavailable``).
    """
    return await _load_config_by_key(  # type: ignore[return-value]
        "computer_use",
        context,
        require_usable_user_store=require_usable_user_store,
    )


def get_computer_use_policy_for_action(
    config: ComputerUseConnectorConfig | None,
    action: str,
) -> str:
    spec = SPECS["computer_use"]
    if str(action or "").strip().lower() in spec.non_configurable_actions:
        return "allow"
    return _policy_for_action(config, action, spec)


def parse_browser_config(value: object) -> BrowserConnectorConfig:
    return _parse_config_by_key("browser", value)  # type: ignore[return-value]


async def load_browser_config(context: dict[str, object] | None = None) -> BrowserConnectorConfig:
    return await _load_config_by_key("browser", context)  # type: ignore[return-value]


def get_browser_policy_for_action(config: BrowserConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["browser"])


def parse_assets_config(value: object) -> AssetsConnectorConfig:
    return _parse_config_by_key("assets", value)  # type: ignore[return-value]


async def load_assets_config(context: dict[str, object] | None = None) -> AssetsConnectorConfig:
    return await _load_config_by_key("assets", context)  # type: ignore[return-value]


def get_assets_policy_for_action(config: AssetsConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["assets"])


def parse_plan_config(value: object) -> PlanConnectorConfig:
    return _parse_config_by_key("plan", value)  # type: ignore[return-value]


async def load_plan_config(context: dict[str, object] | None = None) -> PlanConnectorConfig:
    return await _load_config_by_key("plan", context)  # type: ignore[return-value]


def get_plan_policy_for_action(config: PlanConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["plan"])


def parse_session_config(value: object) -> SessionConnectorConfig:
    return _parse_config_by_key("session", value)  # type: ignore[return-value]


async def load_session_config(context: dict[str, object] | None = None) -> SessionConnectorConfig:
    return await _load_config_by_key("session", context)  # type: ignore[return-value]


def get_session_policy_for_action(config: SessionConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["session"])


def parse_trigger_config(value: object) -> TriggerConnectorConfig:
    return _parse_config_by_key("trigger", value)  # type: ignore[return-value]


async def load_trigger_config(context: dict[str, object] | None = None) -> TriggerConnectorConfig:
    return await _load_config_by_key("trigger", context)  # type: ignore[return-value]


def get_trigger_policy_for_action(config: TriggerConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["trigger"])


async def load_user_connector_config(db: object, user_id: object) -> UserConnectorConfig:
    """Read only the current committed account setting, not turn caches or process env."""
    from sqlalchemy import select

    from kait_os_main.db_models.user_executor_config import UserExecutorConfig

    identifier = coerce_user_identifier(user_id)
    if identifier is None or not is_db_session_usable(db):
        raise RuntimeError("user_config.policy_unavailable")
    result = await db.execute(  # type: ignore[attr-defined]
        select(UserExecutorConfig.env_variables).where(UserExecutorConfig.user_id == identifier)
    )
    variables = result.scalar_one_or_none()
    config = _parse_by_spec((variables or {}).get("USER_CONFIG"), SPECS["user"])
    assert isinstance(config, UserConnectorConfig)
    return config


def parse_corpus_config(value: object) -> CorpusConnectorConfig:
    return _parse_config_by_key("corpus", value)  # type: ignore[return-value]


async def load_corpus_config(context: dict[str, object] | None = None) -> CorpusConnectorConfig:
    return await _load_config_by_key("corpus", context)  # type: ignore[return-value]


def get_corpus_policy_for_action(config: CorpusConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["corpus"])


def parse_skills_config(value: object) -> SkillsConnectorConfig:
    return _parse_config_by_key("skills", value)  # type: ignore[return-value]


async def load_skills_config(context: dict[str, object] | None = None) -> SkillsConnectorConfig:
    return await _load_config_by_key("skills", context)  # type: ignore[return-value]


def get_skills_policy_for_action(config: SkillsConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["skills"])


def parse_generate_config(value: object) -> GenerateConnectorConfig:
    return _parse_config_by_key("generate", value)  # type: ignore[return-value]


async def load_generate_config(context: dict[str, object] | None = None) -> GenerateConnectorConfig:
    return await _load_config_by_key("generate", context)  # type: ignore[return-value]


def get_generate_policy_for_action(config: GenerateConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["generate"])


def parse_world_config(value: object) -> WorldConnectorConfig:
    return _parse_config_by_key("world", value)  # type: ignore[return-value]


async def load_world_config(context: dict[str, object] | None = None) -> WorldConnectorConfig:
    return await _load_config_by_key("world", context)  # type: ignore[return-value]


def get_world_policy_for_action(config: WorldConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["world"])


def parse_admin_config(value: object) -> AdminConnectorConfig:
    return _parse_config_by_key("admin", value)  # type: ignore[return-value]


async def load_admin_config(context: dict[str, object] | None = None) -> AdminConnectorConfig:
    return await _load_config_by_key("admin", context)  # type: ignore[return-value]


def get_admin_policy_for_action(config: AdminConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["admin"])


def parse_commons_config(value: object) -> CommonsConnectorConfig:
    return _parse_config_by_key("commons", value)  # type: ignore[return-value]


async def load_commons_config(context: dict[str, object] | None = None) -> CommonsConnectorConfig:
    return await _load_config_by_key("commons", context, require_usable_user_store=True)  # type: ignore[return-value]


def get_commons_policy_for_action(config: CommonsConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["commons"])


def parse_kait_config(value: object) -> KaitConnectorConfig:
    return _parse_config_by_key("kait", value)  # type: ignore[return-value]


async def load_kait_config(context: dict[str, object] | None = None) -> KaitConnectorConfig:
    return await _load_config_by_key("kait", context)  # type: ignore[return-value]


def get_kait_policy_for_action(config: KaitConnectorConfig | None, action: str) -> str:
    return _policy_for_action(config, action, SPECS["kait"])
