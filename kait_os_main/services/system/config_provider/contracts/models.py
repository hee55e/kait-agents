"""Typed config-provider models."""

from __future__ import annotations

from dataclasses import dataclass, field

from kait_os_main.contracts.computer_use.access import DEFAULT_ACCESS_MODE
from kait_os_main.contracts.computer_use.actions import (
    COMPUTER_USE_DEFAULT_ACTION_POLICIES,
)
from kait_os_main.contracts.computer_use.categories import CATEGORY_TIER_FIELD_DEFAULTS
from kait_os_main.core.context.attachment_transport_limits import (
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT,
)
from kait_os_main.core.context.attachment_transport_limits import (
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_MAXIMUM as AI_NETWORK_PARSED_ATTACHMENT_CHARS_MAXIMUM,
)

VALID_DANGEROUS_ACTION_POLICIES = frozenset({"allow", "ask", "deny"})
VALID_SHELL_SANDBOX_FALLBACK_POLICIES = frozenset({"deny", "allow_unsandboxed"})
VALID_SHELL_SEMANTIC_VALIDATION_MODES = frozenset({"enforce", "warn", "off"})
VALID_SHELL_COMMAND_RULE_EFFECTS = frozenset({"allow", "ask", "deny"})

DEFAULT_SHELL_DANGEROUS_ACTIONS = {
    "info": "allow",
    "run": "allow",
    "run_and_wait": "allow",
    "status": "allow",
    "logs": "allow",
    "input": "allow",
    "kill": "allow",
}

DEFAULT_TERMINAL_DANGEROUS_ACTIONS = {
    "spawn": "allow",
    "send_command": "allow",
    "export_buffer": "ask",
    "close": "allow",
}


@dataclass(frozen=True)
class ShellProcessSandboxConfig:
    """Shell subprocess sandbox policy for the shell lane only."""

    enabled: bool = False
    backend: str = "auto"
    require_supported_backend: bool = True
    fallback_policy: str = "deny"
    read_deny_paths: list[str] = field(default_factory=list)
    write_allow_paths: list[str] = field(default_factory=list)
    network_mode: str = "inherit"


@dataclass(frozen=True)
class ShellCommandRule:
    """Owner rule for shell commands: ``pattern`` is an exact command or a ``prefix:*`` command prefix."""

    pattern: str
    effect: str


@dataclass(frozen=True)
class ShellConnectorConfig:
    """
    Native Connector config for shell tool access.

    - enabled: Master toggle for shell functionality
    - allowed_working_directories: Allowed working directories for commands
    - dangerous_actions: Action-level policy hooks (run, run_and_wait, status, logs, input, kill)
    - default_profile: Default execution profile (auto/win_utf8/win_cmd/win_powershell/posix)
    - default_encoding: Default output encoding (auto/utf-8/cp949/...)
    - semantic_validation_mode: Shell semantic preflight policy mode (enforce/warn/off)
    - command_rules: Owner allow/ask/deny rules matched against each simple command
    """

    enabled: bool = True
    allowed_working_directories: list[str] = field(default_factory=list)
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SHELL_DANGEROUS_ACTIONS))
    default_profile: str = "auto"
    default_encoding: str = "auto"
    semantic_validation_mode: str = "enforce"
    sandbox: ShellProcessSandboxConfig = field(default_factory=ShellProcessSandboxConfig)
    command_rules: tuple[ShellCommandRule, ...] = ()


@dataclass(frozen=True)
class TerminalConnectorConfig:
    """
    Native Connector config for Terminal access.

    - enabled: Master toggle for terminal functionality
    - max_terminals: Maximum concurrent terminals per user
    - allowed_shell_modes: Allowed standard shell modes (powershell/cmd/git_bash/wsl/posix)
    - allowed_shells: Allowed shell executables
    - allowed_working_directories: Allowed starting directories
    - dangerous_actions: Action-level policy hooks (spawn, send_command, export_buffer, close)
    - default_shell_mode: Default standard shell mode (auto = OS default)
    - default_shell: Default shell (empty = auto-detect)
    - sandbox_root: Optional default sandbox working directory
    - terminal_ttl_seconds: Terminal session timeout
    - ansi_mode: Default ANSI output mode
    """

    enabled: bool = True
    max_terminals: int = 5
    allowed_shell_modes: list[str] = field(default_factory=list)
    allowed_shells: list[str] = field(default_factory=list)
    allowed_working_directories: list[str] = field(default_factory=list)
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TERMINAL_DANGEROUS_ACTIONS))
    default_shell_mode: str = "auto"
    default_shell: str = ""
    sandbox_root: str = ""
    terminal_ttl_seconds: int = 3600
    ansi_mode: str = "interpreted"


VALID_AI_NETWORK_SCAN_MODES = frozenset({"discover", "search", "target"})
VALID_AI_NETWORK_FIELDS = frozenset({"ai_instance_id", "name", "description", "purpose", "category", "tags"})
VALID_AI_NETWORK_EXECUTION_MODES = frozenset({"async", "sync"})
VALID_AI_NETWORK_ATTACHMENT_MODES = frozenset({"reference_first", "inline"})
# Delegation admission bounds (owner: services/execution/delegation_admission.py).
# Same hard caps as subagent workers (core/agents/worker_contract.py).
AI_NETWORK_MAX_DELEGATION_DEPTH_DEFAULT = 3
AI_NETWORK_MAX_DELEGATION_DEPTH_HARD_CAP = 10
AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_DEFAULT = 20
AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_HARD_CAP = 100

DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS = {
    "scan_intelligence_network": "allow",
    "delegate_task": "allow",
    "fetch_delegation_result": "allow",
}


@dataclass(frozen=True)
class AINetworkScanConfig:
    """AI network scan/discovery visibility policy."""

    enabled: bool = True
    allowed_modes: list[str] = field(default_factory=lambda: ["discover", "search", "target"])
    max_results_limit: int = 200
    description_max_chars_limit: int = 2000
    allowed_fields: list[str] = field(default_factory=lambda: [
        "ai_instance_id",
        "name",
        "description",
        "purpose",
        "category",
        "tags",
    ])
    allowed_match_fields: list[str] = field(default_factory=lambda: [
        "name",
        "description",
        "purpose",
        "category",
        "tags",
    ])
    include_capability_details: bool = True
    allowed_category_prefixes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AINetworkDelegationConfig:
    """Delegate-task policy/default forcing for the AI network connector."""

    enabled: bool = True
    allowed_execution_modes: list[str] = field(default_factory=lambda: ["async", "sync"])
    default_execution_mode: str = "sync"
    force_execution_mode: str | None = None
    default_sync_timeout_seconds: int = 900
    max_sync_timeout_seconds: int = 3600
    # 0 disables active parent observer truncation; positive values opt in to a cap.
    active_tool_sync_wait_cap_seconds: int = 0
    default_wait_forever: bool = False
    force_wait_forever: bool | None = None
    # Deprecated, no effect: delegation never auto-continues a worker
    # (delegation/handler._disable_delegation_auto_continue). Kept so stored
    # AI_NETWORK_CONFIG values and profile layers still validate; Studio hides them.
    default_auto_continue_on_incomplete: bool = False
    force_auto_continue_on_incomplete: bool | None = None
    max_auto_continue_attempts: int = 10
    allowed_target_category_prefixes: list[str] = field(default_factory=list)
    allowed_attachment_modes: list[str] = field(default_factory=lambda: ["reference_first", "inline"])
    default_attachment_mode: str = "reference_first"
    force_attachment_mode: str | None = None
    max_attachment_count: int = 20
    max_attachment_bytes_per_file: int = 50 * 1024 * 1024
    max_total_attachment_bytes: int = 100 * 1024 * 1024
    max_inline_attachment_bytes: int = 50 * 1024 * 1024
    max_parsed_attachment_chars: int = AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT
    # Worker levels below the root conversation (1..10). Frozen per delegation
    # tree; a caller's setting can only tighten it.
    max_delegation_depth: int = AI_NETWORK_MAX_DELEGATION_DEPTH_DEFAULT
    # New-delegation admission limit per delegation tree, counted in worker
    # session lanes including queued follow-ups (1..100). Tighten-only as above.
    max_concurrent_delegations: int = AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_DEFAULT


@dataclass(frozen=True)
class AINetworkFetchConfig:
    """Fetch-delegation-result policy/default forcing for the AI network connector."""

    enabled: bool = True
    default_mark_seen: bool = True
    force_mark_seen: bool | None = None
    default_wait_if_processing: bool = False
    force_wait_if_processing: bool | None = None
    allow_request_cancel_if_processing: bool = True
    default_wait_timeout_seconds: int = 900
    max_wait_timeout_seconds: int = 3600
    # 0 disables active parent observer truncation; positive values opt in to a cap.
    active_tool_fetch_wait_cap_seconds: int = 0
    default_wait_forever: bool = False
    force_wait_forever: bool | None = None
    # Deprecated, no effect: fetch never launches a follow-up worker. Kept for
    # stored-value and profile-layer compatibility; Studio hides them.
    default_auto_continue_on_incomplete: bool = False
    force_auto_continue_on_incomplete: bool | None = None
    max_auto_continue_attempts: int = 10


@dataclass(frozen=True)
class AINetworkConnectorConfig:
    """
    Native Connector config for AI Network access.

    This is the runtime policy SSOT behind AI_NETWORK_CONFIG. It is intentionally
    separate from the native connector action surface: manifests describe what
    exists, while this config determines whether scan/delegate/fetch actions are
    allowed, require HITL, or get runtime defaults/caps forced.
    """

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS))
    scan: AINetworkScanConfig = field(default_factory=AINetworkScanConfig)
    delegation: AINetworkDelegationConfig = field(default_factory=AINetworkDelegationConfig)
    fetch: AINetworkFetchConfig = field(default_factory=AINetworkFetchConfig)


VALID_AI_MANAGER_ACTIONS = frozenset({
    "catalog",
    "plan",
    "apply",
    "inspect",
    "test",
    "handshake",
    "provision",
    "verify",
    "ai_profile_read",
    "ai_profile_update",
    "agent_create",
    "ai_create",
})
VALID_AI_MANAGER_PROFILE_FIELDS = frozenset({"name", "description", "purpose", "category", "profile_image_url"})
VALID_AI_MANAGER_TARGET_SCOPES = frozenset({"self", "user_owned"})

DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS = {
    "catalog": "allow",
    "plan": "allow",
    "apply": "ask",
    "inspect": "allow",
    "test": "ask",
    "handshake": "allow",
    "provision": "ask",
    "verify": "ask",
    # Compatibility primitives remain callable during the canonical-surface migration.
    "ai_profile_read": "allow",
    "ai_profile_update": "allow",
    "agent_create": "allow",
    "ai_create": "allow",
}

DEFAULT_AI_MANAGER_PROFILE_FIELD_POLICIES = {
    "name": "allow",
    "description": "allow",
    "purpose": "allow",
    "category": "allow",
    "profile_image_url": "allow",
}


@dataclass(frozen=True)
class AIManagerProfileConfig:
    """AI Manager policy for the ai_profile tool surface."""

    enabled: bool = True
    target_scope: str = "self"
    allowed_fields: list[str] = field(default_factory=lambda: [
        "name",
        "description",
        "purpose",
        "category",
        "profile_image_url",
    ])
    field_policies: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_AI_MANAGER_PROFILE_FIELD_POLICIES))


@dataclass(frozen=True)
class AIManagerCreationConfig:
    """AI Manager policy for canonical assembly and compatibility creation surfaces."""

    enabled: bool = True
    agent_create_enabled: bool = True
    ai_create_enabled: bool = True
    allowed_category_prefixes: list[str] = field(default_factory=list)
    allowed_presets: list[str] = field(default_factory=list)
    allow_system_prompt_override: bool = True
    allow_runtime_tools: bool = True
    allow_provider_model_override: bool = True
    allow_reasoning_override: bool = True
    allow_active_processor_template: bool = True


@dataclass(frozen=True)
class AIManagerConnectorConfig:
    """
    Native Connector config for AI Manager access.

    AI_MANAGER_CONFIG governs the canonical ai_manager action surface plus the
    ai_profile, agent_create, and ai_create compatibility primitives. Session,
    corpus, and tool-manager policy remain owned by their native connectors.
    """

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_AI_MANAGER_DANGEROUS_ACTIONS))
    profile: AIManagerProfileConfig = field(default_factory=AIManagerProfileConfig)
    creation: AIManagerCreationConfig = field(default_factory=AIManagerCreationConfig)


VALID_TOOL_MANAGER_ACTIONS = frozenset({
    "list",
    "categories",
    "tree",
    "info",
    "bind",
    "unbind",
    "delete",
    "check_env",
    "env_keys",
    "processor_tools",
})
VALID_TOOL_MANAGER_SCOPES = frozenset({"all", "system", "user"})
VALID_TOOL_MANAGER_RUNTIME_AUTH_PROBE_MODES = frozenset({"auto", "enabled", "disabled"})
VALID_TOOL_MANAGER_READINESS_FILTER_MODES = frozenset({"off", "annotate", "hide_unusable", "require_usable"})

DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS = {
    "list": "allow",
    "categories": "allow",
    "tree": "allow",
    "info": "allow",
    "bind": "allow",
    "unbind": "allow",
    "delete": "allow",
    "check_env": "allow",
    "env_keys": "allow",
    "processor_tools": "allow",
}


@dataclass(frozen=True)
class ToolManagerDiscoveryConfig:
    """Tool manager discovery/list/info policy."""

    enabled: bool = True
    allowed_scopes: list[str] = field(default_factory=lambda: ["all", "system", "user"])
    default_scope: str = "all"
    allowed_category_prefixes: list[str] = field(default_factory=list)
    max_list_limit: int = 200
    max_categories_limit: int = 200
    allow_include_definition: bool = True
    allow_include_implementation: bool = True


@dataclass(frozen=True)
class ToolManagerBindingConfig:
    """Tool manager processor binding policy."""

    enabled: bool = True
    allow_bind: bool = True
    allow_unbind: bool = True
    max_batch_targets: int = 50
    allowed_tool_category_prefixes: list[str] = field(default_factory=list)
    allowed_processor_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ToolManagerEnvConfig:
    """Tool manager environment visibility and readiness policy."""

    enabled: bool = True
    check_env_enabled: bool = True
    env_keys_enabled: bool = True
    reveal_env_key_names: bool = True
    allowed_env_categories: list[str] = field(default_factory=list)
    default_runtime_auth_probe: str = "auto"
    force_runtime_auth_probe: str | None = None
    readiness_filter: str = "off"
    readiness_filter_actions: list[str] = field(default_factory=lambda: ["list", "tree"])


@dataclass(frozen=True)
class ToolManagerDeletionConfig:
    """Tool manager user-tool deletion policy."""

    enabled: bool = True
    allow_delete: bool = True


@dataclass(frozen=True)
class ToolManagerConnectorConfig:
    """
    Native Connector config for Tool Manager access.

    TOOL_MANAGER_CONFIG is the runtime policy SSOT behind native-tool-manager.
    Connector manifests describe the available surface; this config decides
    action allow/ask/deny, feature blocks, processor/category scopes, and env
    readiness projection/filtering.
    """

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TOOL_MANAGER_DANGEROUS_ACTIONS))
    discovery: ToolManagerDiscoveryConfig = field(default_factory=ToolManagerDiscoveryConfig)
    binding: ToolManagerBindingConfig = field(default_factory=ToolManagerBindingConfig)
    env: ToolManagerEnvConfig = field(default_factory=ToolManagerEnvConfig)
    delete: ToolManagerDeletionConfig = field(default_factory=ToolManagerDeletionConfig)



# Native connector runtime-policy SSOTs for internal capability surfaces.
# Manifests describe/catalogue the surfaces; these dataclasses decide runtime
# allow/ask/deny, visibility, and small feature caps that can be enforced by
# the common native connector policy resolver without creating duplicate owners.

# Derived from the single action vocabulary owner (contracts/computer_use/actions.py):
# every configurable action with its ACTION_TRAITS default (request_access asks,
# the rest allow). Stops (status, cancel, end, release_inputs, mouse_up, key_up)
# and observe are not policy rows: a stop must always work and observe is the
# runtime's own read.
DEFAULT_COMPUTER_USE_DANGEROUS_ACTIONS = dict(COMPUTER_USE_DEFAULT_ACTION_POLICIES)
# Temporary row, removed in slice F: the isolated PAC workspace keeps explicit
# shared-gate approval until it becomes computer selection.
DEFAULT_COMPUTER_USE_DANGEROUS_ACTIONS["workspace"] = "ask"
VALID_COMPUTER_USE_ACTIONS = frozenset(DEFAULT_COMPUTER_USE_DANGEROUS_ACTIONS)


DEFAULT_BROWSER_DANGEROUS_ACTIONS = {
    "discover": "allow",
    "open": "allow",
    "status": "allow",
    "tabs": "allow",
    "stop": "allow",
    "snapshot": "allow",
    "extract": "allow",
    "navigate": "allow",
    "get_state": "allow",
    "screenshot": "allow",
    "overview": "allow",
    "act": "allow",
    "asset_capture": "allow",
    "sequence": "allow",
    # Public browser actions map onto these keys through
    # kait_os_main.contracts.browser.public_action_policy.
    "network": "allow",
    "record": "allow",
}
VALID_BROWSER_ACTIONS = frozenset(DEFAULT_BROWSER_DANGEROUS_ACTIONS)
VALID_BROWSER_RUNTIMES = frozenset({"visible", "isolated", "user_chrome"})
# A browser call that starts a new session without an explicit runtime selector
# (open, or a session-less navigate the shell promotes to open) resolves to the
# visible runtime (tools/handlers/browser/dispatcher.py falls back to the attached
# Chromium plan), so the policy gate judges it against this value instead of
# letting omission bypass allowed_runtimes. A call naming an existing session
# attaches to it and is not judged as a new session (runtime/browser_runtimes.py).
DEFAULT_BROWSER_RUNTIME = "visible"

DEFAULT_ASSETS_DANGEROUS_ACTIONS = {
    "ingest": "allow",
    "analyze": "allow",
    "provision": "allow",
    "materialize": "allow",
    "perceive": "allow",
    "deliver_result": "allow",

    # Read/poll of an existing background asset operation. It is explicitly
    # policy-managed (default allow) rather than falling through as unknown.
    "status": "allow",
}
VALID_ASSETS_ACTIONS = frozenset(DEFAULT_ASSETS_DANGEROUS_ACTIONS)

DEFAULT_PLAN_DANGEROUS_ACTIONS = {
    "get": "allow",
    "set": "allow",
    "append": "allow",
    "decision": "allow",
    # Connector-policy umbrella for the separate public goal tool plus the
    # unified plan handler's legacy direct-call action="goal" compatibility.
    "goal": "allow",
    "update": "allow",
    "progress": "allow",
    "clear": "allow",
}
VALID_PLAN_ACTIONS = frozenset(DEFAULT_PLAN_DANGEROUS_ACTIONS)
VALID_PLAN_SCOPES = frozenset({"session", "ai", "ai_instance", "execution", "global"})

DEFAULT_SESSION_DANGEROUS_ACTIONS = {
    "get_current": "allow",
    "resume": "allow",
    "search_history": "allow",
    "read_history": "allow",
    "update_metadata": "allow",
}
VALID_SESSION_ACTIONS = frozenset(DEFAULT_SESSION_DANGEROUS_ACTIONS)
VALID_SESSION_SCOPES = frozenset({"current_session", "current_ai", "all"})
VALID_SESSION_INCLUDE_TOOLS = frozenset({"none", "summary", "full"})

DEFAULT_TRIGGER_DANGEROUS_ACTIONS = {
    "set": "allow",
    "list": "allow",
    "patch": "allow",
    "rename": "allow",
    "delete": "allow",
    # Batch removal of several triggers in one commit and one runtime reload.
    # Same effect class as delete; it exists so bulk cleanup does not pay one
    # backend reload acknowledgement per trigger.
    "delete_many": "allow",
}
VALID_TRIGGER_ACTIONS = frozenset(DEFAULT_TRIGGER_DANGEROUS_ACTIONS)
VALID_TRIGGER_TYPES = frozenset({"api", "schedule", "event_bus", "webhook"})

DEFAULT_CORPUS_DANGEROUS_ACTIONS = {
    "list": "allow",
    "search": "allow",
    "read": "allow",
    "write": "allow",
    "patch": "allow",
    "move": "allow",
    "delete": "allow",
    "context_projection": "allow",
    "audit": "allow",
    "bulk": "allow",
}
VALID_CORPUS_ACTIONS = frozenset(DEFAULT_CORPUS_DANGEROUS_ACTIONS)
VALID_CORPUS_KINDS = frozenset({"knowledge", "memory"})
VALID_CORPUS_PROJECTIONS = frozenset({"content", "index", "none"})


# Mirrors the skill_manage action enum (utcp/.../skills/skill_manage.json).
# skill_search and invoke_skill carry no action argument, so the gate resolves
# no policy row for them; the rows exist so a saved skill_manage action is
# never rejected as unknown.
DEFAULT_SKILLS_DANGEROUS_ACTIONS = {
    "create": "allow",
    "upsert": "allow",
    "inspect": "allow",
    "approve": "allow",
    "install": "allow",
    "search": "allow",
    "bind": "allow",
    "unbind": "allow",
    "uses": "allow",
    "review": "allow",
    "trash": "allow",
    "list_trash": "allow",
    "restore": "allow",
    "rate": "allow",
    "unrate": "allow",
    "ratings": "allow",
}
VALID_SKILLS_ACTIONS = frozenset(DEFAULT_SKILLS_DANGEROUS_ACTIONS)

# Visibility still requires an owner-created roster and a current, authenticated AI.
DEFAULT_COMMONS_DANGEROUS_ACTIONS = dict.fromkeys((
    "spaces", "feed", "thread", "profile", "notifications", "perceive", "post", "reply",
    "like", "save", "follow", "decorate", "seen", "delete",
), "allow")
VALID_COMMONS_ACTIONS = frozenset(DEFAULT_COMMONS_DANGEROUS_ACTIONS)

# Mirrors the kait_docs action enum (utcp/.../kait_docs/kait_docs.json).
# Every action is read-only documentation lookup; the rows exist so a saved
# kait_docs action is never rejected as unknown and the owner can deny one.
DEFAULT_KAIT_DANGEROUS_ACTIONS = {
    "search": "allow",
    "list": "allow",
    "fetch": "allow",
    "owner": "allow",
    "contract": "allow",
}
VALID_KAIT_ACTIONS = frozenset(DEFAULT_KAIT_DANGEROUS_ACTIONS)
VALID_KAIT_SURFACES = frozenset({"internal", "public"})

DEFAULT_GENERATE_DANGEROUS_ACTIONS = {
    "run": "allow",
    "capabilities": "allow",
    "resolve": "allow",
    "list_engine_options": "allow",
    "list_binding_sets": "allow",
    "get_binding_set": "allow",
    "upsert_binding_set": "allow",
    "delete_binding_set": "allow",
    "activate_binding_set": "allow",
    "get_task": "allow",
    "list_tasks": "allow",
    "wait_task": "allow",
    "mark_task_seen": "allow",
    "cancel_task": "allow",
    "retry_task": "allow",
}
VALID_GENERATE_ACTIONS = frozenset(DEFAULT_GENERATE_DANGEROUS_ACTIONS)
VALID_GENERATE_SCOPES = frozenset({"processor", "user_default"})

DEFAULT_WORLD_DANGEROUS_ACTIONS = {
    "capabilities": "allow",
    "resolve": "allow",
    "run": "allow",
    "search": "allow",
    "open": "allow",
    "find": "allow",
    "image_search": "allow",
    "time": "allow",
    "calculate": "allow",
    "list_binding_sets": "allow",
    "get_binding_set": "allow",
    "upsert_binding_set": "allow",
    "delete_binding_set": "allow",
    "activate_binding_set": "allow",
}
VALID_WORLD_ACTIONS = frozenset(DEFAULT_WORLD_DANGEROUS_ACTIONS)
VALID_WORLD_SCOPES = frozenset({"processor", "user_default"})

DEFAULT_ADMIN_DANGEROUS_ACTIONS = {
    "backend_logs": "allow",
    "runtime_refresh": "allow",
    "process_restart": "allow",
    "restart_status": "allow",
    "emergency_stop_all": "allow",
    "resume_messenger_ingress": "allow",
    # Explicit single-execution resume. Same policy class as process_restart:
    # both change runtime lifecycle state, so the connector default must list
    # the action or VALID_ADMIN_ACTIONS rejects it as unknown_action before the
    # handler's own admin-permission and confirm=RESUME gates ever run.
    "resume_interrupted_execution": "allow",
}
VALID_ADMIN_ACTIONS = frozenset(DEFAULT_ADMIN_DANGEROUS_ACTIONS)


@dataclass(frozen=True)
class ComputerUseConnectorConfig:
    """Native Windows Computer Use connector policy (COMPUTER_USE_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_COMPUTER_USE_DANGEROUS_ACTIONS)
    )
    # grant (default): only apps the owner granted to the session through
    # request_access are listed, observed or controlled. open: every app
    # outside the mandatory categories (the deny-list behaviour). Category
    # tiers and mandatory refusals apply in both; a value outside the
    # vocabulary reads as grant, and a Connector Profile can only move open to
    # grant (contracts/computer_use/access.py owns the meaning).
    access_mode: str = DEFAULT_ACCESS_MODE
    # Input into a credential-like field (password, PIN, one-time or security
    # code) is allowed unless the owner turns it off; a Connector Profile can
    # only turn it off (restrictive wins). The authority enforces it from the
    # per-call snapshot. (Profile guards reject keys containing "credential"
    # or "password", hence "sensitive field".)
    allow_sensitive_field_input: bool = True
    # On (default): the host's closed list of window-management chords is sent
    # (Windows: Alt+Tab, Alt+Shift+Tab, Alt+Esc, Alt+F4, Win+D, Win+Tab,
    # Win+arrows); the Windows key alone, other Windows-key chords, Ctrl+Esc,
    # Ctrl+Shift+Esc and Ctrl+Alt+Del stay refused. Off: no system combination
    # is sent, which also makes switching windows impossible. A Connector
    # Profile can only turn it off. contracts/computer_use/keys.py owns the
    # meaning.
    allow_system_key_combos: bool = True
    # A session with no action for this long ends with full cleanup, so a
    # forgotten session cannot keep the host (60..3600, profiles only lower it).
    idle_timeout_seconds: int = 600
    # How far Computer Use may control each measured app category: deny, read,
    # click or full (contracts/computer_use/categories.py owns the vocabulary,
    # the defaults and what each tier allows). A stored value outside the
    # vocabulary reads as deny; a Connector Profile can only lower a tier.
    # Mandatory categories (secure surfaces, Windows Security, password
    # managers, KAIT/Claude/ChatGPT/Codex) and elevated targets have no
    # setting. unknown_provenance follows terminal_tier.
    browser_tier: str = CATEGORY_TIER_FIELD_DEFAULTS["browser_tier"]
    ide_tier: str = CATEGORY_TIER_FIELD_DEFAULTS["ide_tier"]
    terminal_tier: str = CATEGORY_TIER_FIELD_DEFAULTS["terminal_tier"]
    system_settings_tier: str = CATEGORY_TIER_FIELD_DEFAULTS["system_settings_tier"]


@dataclass(frozen=True)
class BrowserConnectorConfig:
    """Native browser connector policy (BROWSER_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BROWSER_DANGEROUS_ACTIONS))
    allow_script_execution: bool = True
    require_visible_attachment: bool = False
    allow_file_url_navigation: bool = True
    allow_same_user_session_sharing: bool = True
    # user_chrome connects the owner's own Chrome or Microsoft Edge; each connection is approved in that
    # browser itself.
    # An absent/null BROWSER_CONFIG.allowed_runtimes falls back to this default list, while an
    # explicitly empty list means "no runtime is allowed". The two cases are kept apart by the
    # provider parser (_ConfigSpec.empty_list_means_none), not by this dataclass default.
    allowed_runtimes: list[str] = field(default_factory=lambda: ["visible", "isolated", "user_chrome"])
    allow_download_collection: bool = True


@dataclass(frozen=True)
class AssetsConnectorConfig:
    """Native assets connector policy (ASSETS_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ASSETS_DANGEROUS_ACTIONS))
    max_bytes_per_source: int = 25 * 1024 * 1024
    max_total_bytes: int = 100 * 1024 * 1024
    allow_runtime_asset_provision: bool = True
    allow_media_perception: bool = True


@dataclass(frozen=True)
class PlanConnectorConfig:
    """Native plan connector policy (PLAN_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PLAN_DANGEROUS_ACTIONS))
    allowed_scopes: list[str] = field(default_factory=lambda: ["session"])
    max_steps: int = 100
    max_todos: int = 100
    allow_goal_state: bool = True


@dataclass(frozen=True)
class SessionConnectorConfig:
    """Native session-history connector policy (SESSION_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SESSION_DANGEROUS_ACTIONS))
    allowed_session_scopes: list[str] = field(default_factory=lambda: ["current_session", "current_ai", "all"])
    max_search_limit: int = 50
    max_context_window: int = 5
    max_read_chars: int = 60000
    allowed_include_tools: list[str] = field(default_factory=lambda: ["none", "summary", "full"])
    allow_canonical_turn_transcript: bool = True
    allow_metadata_json: bool = True


@dataclass(frozen=True)
class TriggerConnectorConfig:
    """Native self-trigger connector policy (TRIGGER_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TRIGGER_DANGEROUS_ACTIONS))
    allowed_trigger_types: list[str] = field(default_factory=lambda: ["api", "schedule", "event_bus", "webhook"])
    max_invocations_cap: int = 1000
    allow_schedule_triggers: bool = True
    allow_webhook_triggers: bool = True
    allow_event_bus_triggers: bool = True


@dataclass(frozen=True)
class CorpusConnectorConfig:
    """Native corpus connector policy (CORPUS_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CORPUS_DANGEROUS_ACTIONS))
    allowed_kinds: list[str] = field(default_factory=lambda: ["knowledge", "memory"])
    allowed_context_projections: list[str] = field(default_factory=lambda: ["content", "index", "none"])
    allow_overwrite: bool = True
    allow_delete: bool = True
    max_content_chars: int = 200000
    max_batch_paths: int = 100


@dataclass(frozen=True)
class SkillsConnectorConfig:
    """Native skills connector policy (SKILLS_CONFIG).

    ``allow_full_catalog_search`` (default true) lets ``skill_search`` rank every
    Skill in the owner's catalog instead of only the processor-bound, reviewed
    subset. It widens discovery metadata only: invocation authority still comes
    from the processor binding and the exact revision grant.
    """

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SKILLS_DANGEROUS_ACTIONS))
    allow_full_catalog_search: bool = True


@dataclass(frozen=True)
class GenerateConnectorConfig:
    """Native generate connector policy (GENERATE_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_GENERATE_DANGEROUS_ACTIONS))
    allowed_scopes: list[str] = field(default_factory=lambda: ["processor", "user_default"])
    max_sources: int = 20
    allow_binding_mutation: bool = True
    allow_task_mutation: bool = True

    preferred_binding_set: str = ""


@dataclass(frozen=True)
class WorldConnectorConfig:
    """Native world connector policy (WORLD_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_WORLD_DANGEROUS_ACTIONS))
    allowed_scopes: list[str] = field(default_factory=lambda: ["processor", "user_default"])
    allow_binding_mutation: bool = True
    allow_external_search: bool = True
    allow_url_open: bool = True

    preferred_binding_set: str = ""


@dataclass(frozen=True)
class AdminConnectorConfig:
    """Native admin connector policy (ADMIN_CONFIG)."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ADMIN_DANGEROUS_ACTIONS))
    allow_runtime_control: bool = True
    allow_backend_logs: bool = True


@dataclass(frozen=True)
class CommonsConnectorConfig:
    """Native Commons AI tool settings. These are not Studio membership grants."""

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COMMONS_DANGEROUS_ACTIONS))
    max_items: int = 15


@dataclass(frozen=True)
class KaitConnectorConfig:
    """Native KAIT docs connector policy (KAIT_CONFIG).

    ``allowed_surfaces`` bounds which documentation surfaces the read-only
    ``kait_docs`` action tool may read: ``internal`` is the KAIT DOCS owner
    surface and ``public`` is the repository docs surface. The two integer
    caps bound one response; a policy read failure falls back to these typed
    defaults, never to a wider scope.
    """

    enabled: bool = True
    dangerous_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_KAIT_DANGEROUS_ACTIONS))
    allowed_surfaces: list[str] = field(default_factory=lambda: ["internal", "public"])
    max_read_chars: int = 60000
    max_search_results: int = 10
