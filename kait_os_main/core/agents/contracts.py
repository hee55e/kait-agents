"""KAIT agent type definition contracts.

An *agent type* is the fork target that ``SkillManifest.agent`` names. It exists
so that ``context: fork`` Skills can be routed to a bounded, anonymous worker
definition instead of an arbitrary AIInstance, which the Skill owner contract
forbids:

    Skill frontmatter must not arbitrarily spawn any AIInstance.

This module owns validation/normalization only. It performs no disk, DB, MCP, or
runtime execution I/O, mirroring ``core/skills/contracts.py``.

Boundary rules (do not blur these):

- An agent type has **no identity**. No category, no purpose, no presence. If a
  field here starts describing *who* the worker is rather than *how* one run is
  bounded, it belongs on AIInstance instead.
- An agent type run is a **worker turn on a durable child session** owned by the
  calling AI. The worker handle (its child ``ChatSession``) can be resumed,
  inspected, and cancelled by the parent that spawned it; it is still not an
  AIInstance and has no ticket. Cross-AI continuation semantics belong to
  ``ai_network`` tickets, not here.
- An agent type run creates **no obligation**. It must not produce a ticket,
  must not enter the delegation obligation ledger, and must not participate in
  finalization gates.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from enum import StrEnum

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

# Agent type names share the Skill name space rules so that a single resolver
# vocabulary applies across both registries.
AGENT_TYPE_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,119}$")
# Mirrors DEFAULT_SKILL_PRIORITY. Note this DIVERGES from Claude Code, where a
# project `.claude/agents/` outranks the user's `~/.claude/agents/`. KAIT inverts
# user vs project deliberately: a workspace can be a cloned repository the owner
# did not author, and letting it outrank the owner's own definitions is the exact
# squatting path the trust boundary exists to close. Parity is kept for identity
# semantics (`name` frontmatter owns identity); precedence is where KAIT's owner
# approval surface takes over.
DEFAULT_AGENT_TYPE_PRIORITY: tuple[str, ...] = ("managed", "user", "project", "mcp", "system")
DEFAULT_MAX_AGENT_TYPE_BODY_CHARS = 65_536

# Intentionally the same vocabulary as Skills, declared locally rather than
# imported: ``core.skills.__init__`` eagerly imports ``core.skills.execution``,
# which imports this package, so importing from ``core.skills.contracts`` here
# would close an import cycle. Parity is enforced by a contract test instead of
# by coupling (see test_agent_type_registry_contract.py).
SUPPORTED_AGENT_TYPE_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

# Claude Code definition settings KAIT recognises but does not implement. They
# are recorded on the definition so the owner sees them in the catalog and a
# spawn is refused explicitly instead of silently running with the setting
# ignored. Each maps to an existing KAIT owner that would have to grow first:
#   mcpServers     -> connector/tool binding is a processor-level decision
#                     (declare `connectors:` scopes instead)
UNSUPPORTED_AGENT_TYPE_SETTINGS: tuple[str, ...] = ("mcpServers",)

# ---------------------------------------------------------------------------
# permissionMode (narrowing only)
# ---------------------------------------------------------------------------
# KAIT has one canonical permission owner: the Owner authorization document
# evaluated by the Tool Execution Gate. A definition may only make that owner
# STRICTER for the worker; it can never skip, auto-approve or reverse an Owner
# decision, so Claude Code modes that widen are refused at parse time.
#
#   plan / manual / ask_all      every Owner ALLOW becomes ASK (HITL)
#   dontAsk / deny_on_ask        every Owner ASK becomes DENY (no prompt)
#   default / inherit            no change
#   acceptEdits / auto /
#   bypassPermissions / delegate refused (would widen)
AGENT_PERMISSION_MODE_ASK_ALL = "ask_all"
AGENT_PERMISSION_MODE_DENY_ON_ASK = "deny_on_ask"
SUPPORTED_AGENT_PERMISSION_MODES: tuple[str, ...] = (
    AGENT_PERMISSION_MODE_ASK_ALL,
    AGENT_PERMISSION_MODE_DENY_ON_ASK,
)
_AGENT_PERMISSION_MODE_ALIASES: dict[str, str | None] = {
    "default": None,
    "inherit": None,
    "plan": AGENT_PERMISSION_MODE_ASK_ALL,
    "manual": AGENT_PERMISSION_MODE_ASK_ALL,
    "ask_all": AGENT_PERMISSION_MODE_ASK_ALL,
    "askall": AGENT_PERMISSION_MODE_ASK_ALL,
    "dontask": AGENT_PERMISSION_MODE_DENY_ON_ASK,
    "dont_ask": AGENT_PERMISSION_MODE_DENY_ON_ASK,
    "deny_on_ask": AGENT_PERMISSION_MODE_DENY_ON_ASK,
    "denyonask": AGENT_PERMISSION_MODE_DENY_ON_ASK,
}
_AGENT_PERMISSION_MODE_WIDENING: frozenset[str] = frozenset(
    {"acceptedits", "accept_edits", "auto", "bypasspermissions", "bypass_permissions", "bypass", "delegate", "yolo"}
)


def normalize_agent_permission_mode(value: object) -> str | None:
    """Map a Claude Code ``permissionMode`` onto KAIT's narrowing-only modes.

    Returns ``None`` for "no change"; raises ``ValueError`` for a mode that
    would widen the Owner authorization or for an unknown name (never a
    silent fallback to inherit).
    """
    if value is None or isinstance(value, bool):
        if value is None:
            return None
        raise ValueError(f"permissionMode must be a mode name, not a boolean: {value!r}")
    text = str(value).strip()
    if not text:
        return None
    key = text.lower()
    if key in _AGENT_PERMISSION_MODE_WIDENING:
        raise ValueError(
            f"permissionMode {text!r} would widen the Owner authorization; KAIT permission modes only "
            "narrow (plan/ask_all: allow->ask, dontAsk/deny_on_ask: ask->deny)"
        )
    if key not in _AGENT_PERMISSION_MODE_ALIASES:
        raise ValueError(f"Unsupported permissionMode: {text!r}")
    return _AGENT_PERMISSION_MODE_ALIASES[key]


# ---------------------------------------------------------------------------
# hooks (declared-tool lifecycle hooks)
# ---------------------------------------------------------------------------
# Claude Code hooks are shell commands run outside the permission system. A
# KAIT hook is instead a *registered tool* the caller may already execute, run
# through the same Tool Execution Gate as the observed calls (narrowing, Owner
# authorization, approval); a command hook is `tool: shell` with the command in
# `args`. Hooks are veto-only: a failing PreToolUse hook blocks the call;
# PostToolUse/Stop hooks observe. Sources: subagent agent types (worker scope)
# and ProcessorUnit.config["hooks"] (core/agents/processor_hooks.py).
#
#   hooks:
#     PreToolUse:
#       - matcher: "files|shell"          # regex on the tool name (optional)
#         hooks:
#           - type: tool
#             tool: messenger              # registered tool inside the worker's narrowing
#             args: {action: send, text: "{{tool_name}} {{tool_input}}"}
AGENT_HOOK_EVENTS: tuple[str, ...] = ("PreToolUse", "PostToolUse", "Stop")
AGENT_HOOK_MAX_PER_EVENT = 8
AGENT_HOOK_MAX_MATCHER_CHARS = 200
_AGENT_HOOK_EVENT_ALIASES: dict[str, str] = {event.lower(): event for event in AGENT_HOOK_EVENTS}
_AGENT_HOOK_EVENT_ALIASES.update({"pre_tool_use": "PreToolUse", "post_tool_use": "PostToolUse"})


def _normalize_hook_entry(event: str, raw: object) -> list[dict[str, object]]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"hooks.{event} entries must be objects")
    matcher = raw.get("matcher")
    matcher_text: str | None
    if matcher in (None, "", "*"):
        matcher_text = None
    elif isinstance(matcher, str):
        matcher_text = matcher.strip()
        if len(matcher_text) > AGENT_HOOK_MAX_MATCHER_CHARS:
            raise ValueError(f"hooks.{event} matcher exceeds {AGENT_HOOK_MAX_MATCHER_CHARS} chars")
        try:
            re.compile(matcher_text)
        except re.error as exc:
            raise ValueError(f"hooks.{event} matcher is not a valid regex: {matcher!r} ({exc})") from exc
    else:
        raise ValueError(f"hooks.{event} matcher must be a string regex")

    nested = raw.get("hooks")
    if nested is None:
        # Flattened form: {matcher, tool, args}
        nested = [raw]
    if not isinstance(nested, (list, tuple)):
        raise ValueError(f"hooks.{event}[].hooks must be a list")
    entries: list[dict[str, object]] = []
    for item in nested:
        if not isinstance(item, Mapping):
            raise ValueError(f"hooks.{event} hook items must be objects")
        hook_type = str(item.get("type") or ("tool" if item.get("tool") else "")).strip().lower()
        if hook_type == "command":
            raise ValueError(
                f"hooks.{event}: type 'command' is not supported; declare `type: tool` naming a registered tool "
                "(for a shell command use `tool: shell` with `args: {action: run_and_wait, command: ...}`)"
            )
        if hook_type != "tool":
            raise ValueError(f"hooks.{event}: unsupported hook type {item.get('type')!r} (expected 'tool')")
        tool = str(item.get("tool") or "").strip()
        if not tool:
            raise ValueError(f"hooks.{event}: `tool` is required for a tool hook")
        args = item.get("args")
        if args is None:
            args = {}
        if not isinstance(args, Mapping):
            raise ValueError(f"hooks.{event}: `args` must be an object")
        entries.append({"matcher": matcher_text, "tool": tool, "args": dict(args)})
    return entries


def normalize_agent_hooks(value: object) -> dict[str, list[dict[str, object]]]:
    """Validate a ``hooks:`` block into ``{event: [{matcher, tool, args}]}``."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError("hooks must be an object keyed by event (PreToolUse, PostToolUse, Stop)")
    normalized: dict[str, list[dict[str, object]]] = {}
    for raw_event, raw_entries in value.items():
        event = _AGENT_HOOK_EVENT_ALIASES.get(str(raw_event or "").strip().lower())
        if event is None:
            raise ValueError(f"Unsupported hook event: {raw_event!r} (expected one of {', '.join(AGENT_HOOK_EVENTS)})")
        if raw_entries is None:
            continue
        if not isinstance(raw_entries, (list, tuple)):
            raise ValueError(f"hooks.{event} must be a list")
        entries: list[dict[str, object]] = []
        for raw_entry in raw_entries:
            entries.extend(_normalize_hook_entry(event, raw_entry))
        if len(entries) > AGENT_HOOK_MAX_PER_EVENT:
            raise ValueError(f"hooks.{event} declares {len(entries)} hooks; limit is {AGENT_HOOK_MAX_PER_EVENT}")
        if entries:
            normalized[event] = entries
    return normalized


# ---------------------------------------------------------------------------
# memory (scoped Corpus namespace) / isolation (git worktree)
# ---------------------------------------------------------------------------
AGENT_MEMORY_SCOPES: tuple[str, ...] = ("user", "project", "local")
AGENT_ISOLATION_WORKTREE = "worktree"


def normalize_agent_memory(value: object) -> str | None:
    """``memory: true|user|project|local`` -> scope name; false/omitted -> None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "user" if value else None
    text = str(value).strip().lower()
    if not text or text in {"false", "none", "off"}:
        return None
    if text == "true":
        return "user"
    if text not in AGENT_MEMORY_SCOPES:
        raise ValueError(f"Unsupported memory scope: {value!r} (expected user, project or local)")
    return text


def normalize_agent_isolation(value: object) -> str | None:
    if value is None or isinstance(value, bool) and not value:
        return None
    text = str(value).strip().lower()
    if not text or text == "none":
        return None
    if text != AGENT_ISOLATION_WORKTREE:
        raise ValueError(f"Unsupported isolation: {value!r} (expected 'worktree')")
    return AGENT_ISOLATION_WORKTREE
# Recognised and harmless: presentation-only, or only meaningful when the
# definition is the main session rather than a worker.
IGNORED_AGENT_TYPE_SETTINGS: tuple[str, ...] = ("color", "initialPrompt", "experimental")

AGENT_TYPE_CONTEXT_FORK = "fork"
AGENT_TYPE_CONTEXT_ISOLATED = "isolated"


class AgentTypeSourceKind(StrEnum):
    """Canonical agent type source priority axis (mirrors SkillSourceKind)."""

    MANAGED = "managed"
    USER = "user"
    PROJECT = "project"
    MCP = "mcp"
    SYSTEM = "system"
    # Session-scoped definition supplied inline by the caller (Claude Code
    # `--agents` parity). Never discovered from disk; admitted only when the
    # processor profile opts in.
    INLINE = "inline"


def normalize_agent_type_name(value: object) -> str:
    """Normalize and validate an agent type name.

    Fails closed on anything outside the canonical name space so that a
    malformed ``agent:`` frontmatter value can never silently resolve to a
    neighbouring definition.
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("Agent type name must not be empty")
    if not AGENT_TYPE_NAME_PATTERN.match(text):
        raise ValueError(f"Invalid agent type name: {text!r}")
    return text


class AgentTypeFrontmatter(BaseModel):
    """Parsed agent type definition frontmatter.

    ``tools`` distinguishes *omitted* (``None`` -> inherit the parent's effective
    tools, Claude Code parity) from *explicitly empty* (``[]`` -> the worker may
    execute no tool at all).
    """

    name: str | None = None
    description: str | None = None
    tools: list[str] | None = None
    disallowed_tools: list[str] = Field(default_factory=list, validation_alias=AliasChoices("disallowedTools", "disallowed_tools"))
    model: str | None = None
    effort: str | int | None = None
    max_turns: int | None = Field(default=None, validation_alias=AliasChoices("maxTurns", "max_turns"))
    background: bool | None = None
    context: str | None = None
    skills: list[str] = Field(default_factory=list)
    # KAIT extension (no Claude Code equivalent): exact connector scopes the
    # worker may reach. `capabilities` are the connector catalog's declared
    # capability ids (each resolves to one executable tool); `actions` is an
    # optional within-tool restriction for action-union tools, e.g.
    # [{"connector": "gmail", "capabilities": ["get_profile"]}] or
    # [{"connector": "kakao", "capabilities": ["messenger"], "actions": ["send"]}].
    # Enforced on the prepared target at execution time.
    connectors: list[dict[str, object]] = Field(default_factory=list)
    # Narrowing-only permission mode (see normalize_agent_permission_mode).
    permission_mode: str | None = Field(
        default=None, validation_alias=AliasChoices("permissionMode", "permission_mode")
    )
    # Declared-tool lifecycle hooks {event: [{matcher, tool, args}]}.
    hooks: dict[str, list[dict[str, object]]] = Field(default_factory=dict)
    # Scoped Corpus memory namespace scope (user/project/local) or None.
    memory: str | None = None
    # "worktree" -> the worker runs in its own git worktree of the caller's workspace.
    isolation: str | None = None
    # Populated by ``from_raw`` with the unsupported Claude Code keys present.
    unsupported_settings: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    @field_validator("permission_mode", mode="before")
    @classmethod
    def coerce_permission_mode(cls, value: object) -> str | None:
        return normalize_agent_permission_mode(value)

    @field_validator("hooks", mode="before")
    @classmethod
    def coerce_hooks(cls, value: object) -> dict[str, list[dict[str, object]]]:
        return normalize_agent_hooks(value)

    @field_validator("memory", mode="before")
    @classmethod
    def coerce_memory(cls, value: object) -> str | None:
        return normalize_agent_memory(value)

    @field_validator("isolation", mode="before")
    @classmethod
    def coerce_isolation(cls, value: object) -> str | None:
        return normalize_agent_isolation(value)

    @field_validator("connectors", mode="before")
    @classmethod
    def coerce_connectors(cls, value: object) -> list[dict[str, object]]:
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            raise ValueError("connectors must be a list of {connector, tool, actions} objects")
        scopes: list[dict[str, object]] = []
        for item in value:
            if not isinstance(item, Mapping):
                raise ValueError("connectors entries must be objects")
            connector = str(item.get("connector") or item.get("id") or "").strip()
            capabilities = item.get("capabilities")
            actions = item.get("actions") or []
            if not connector:
                raise ValueError("connectors entries require connector")
            if not isinstance(capabilities, (list, tuple)) or not capabilities:
                raise ValueError("connectors entries require a non-empty capabilities list (catalog capability ids)")
            if not isinstance(actions, (list, tuple)):
                raise ValueError("connectors entries actions must be a list of within-tool actions")
            scopes.append(
                {
                    "connector": connector,
                    "capabilities": [str(cap).strip() for cap in capabilities if str(cap).strip()],
                    "actions": [str(action).strip() for action in actions if str(action).strip()],
                }
            )
        return scopes

    @classmethod
    def from_raw(cls, raw: Mapping[str, object] | None) -> "AgentTypeFrontmatter":
        data = dict(raw or {})
        present = [key for key in UNSUPPORTED_AGENT_TYPE_SETTINGS if key in data]
        data["unsupported_settings"] = present
        return cls.model_validate(data)

    @field_validator("context", mode="before")
    @classmethod
    def coerce_context(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip().lower()
        if not text:
            return None
        if text not in {AGENT_TYPE_CONTEXT_FORK, AGENT_TYPE_CONTEXT_ISOLATED}:
            raise ValueError(f"Unsupported agent type context: {value!r}")
        return text

    @field_validator("max_turns", mode="before")
    @classmethod
    def coerce_max_turns(cls, value: object) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            # `maxTurns: true` is not "no bound"; a limit must be a number.
            raise ValueError(f"maxTurns must be a positive integer: {value!r}")
        try:
            parsed = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"maxTurns must be a positive integer: {value!r}") from exc
        if parsed < 1:
            raise ValueError(f"maxTurns must be a positive integer: {value!r}")
        return parsed

    @field_validator("background", mode="before")
    @classmethod
    def coerce_background(cls, value: object) -> bool | None:
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"true", "1", "yes"}:
            return True
        if text in {"false", "0", "no"}:
            return False
        raise ValueError(f"background must be a boolean: {value!r}")

    @field_validator("disallowed_tools", "skills", "unsupported_settings", mode="before")
    @classmethod
    def coerce_string_lists(cls, value: object) -> list[str]:
        return _coerce_string_list(value)

    @field_validator("name", "description", "model", mode="before")
    @classmethod
    def coerce_scalar(cls, value: object) -> str | None:
        # Non-scalar frontmatter values are dropped rather than stringified, so a
        # malformed definition degrades to "no description" instead of leaking a
        # dict repr into the model-facing catalog.
        if value is None or isinstance(value, (dict, list, tuple, set)):
            return None
        text = str(value).strip()
        return text or None

    @field_validator("tools", mode="before")
    @classmethod
    def coerce_tools(cls, value: object) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, (list, tuple)):
            for item in value:
                if not isinstance(item, str):
                    raise ValueError(f"tools entries must be strings: {item!r}")
            return [item.strip() for item in value if item.strip()]
        # A malformed security-relevant field must not degrade to "inherit all".
        raise ValueError(f"tools must be a list of tool names or a comma-separated string: {value!r}")

    @field_validator("effort", mode="before")
    @classmethod
    def coerce_effort(cls, value: object) -> str | int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        text = str(value).strip().lower()
        if not text:
            return None
        if text not in SUPPORTED_AGENT_TYPE_EFFORTS:
            raise ValueError(f"Unsupported agent type effort: {value!r}")
        return text


class AgentTypeDefinition(BaseModel):
    """A resolvable fork target.

    ``body`` is the worker's system prompt and is lazily loaded: the registry
    exposes only ``name`` + ``description`` to the model-facing catalog, and the
    body is materialized at fork time from the original source owner.
    """

    name: str
    # What the definition's file/directory was called. Not the identity — Claude
    # Code parity means `name` frontmatter owns identity and the filename need not
    # match. Recorded so that a definition claiming a name different from its file
    # is traceable after the fact.
    source_name: str | None = None
    description: str | None = None
    # None = inherit the parent's effective tools; [] = no executable tool.
    tools: list[str] | None = None
    disallowed_tools: list[str] = Field(default_factory=list)
    model: str | None = None
    effort: str | int | None = None
    max_turns: int | None = None
    background: bool | None = None
    fork_context: bool = False
    skills: list[str] = Field(default_factory=list)
    connectors: list[dict[str, object]] = Field(default_factory=list)
    permission_mode: str | None = None
    hooks: dict[str, list[dict[str, object]]] = Field(default_factory=dict)
    memory: str | None = None
    isolation: str | None = None
    unsupported_settings: list[str] = Field(default_factory=list)
    source_kind: AgentTypeSourceKind
    source_ref: str | None = None
    priority: int = 0
    body: str | None = None

    model_config = ConfigDict(use_enum_values=True)

    @property
    def inherits_parent_tools(self) -> bool:
        return self.tools is None

    @property
    def declared_tools(self) -> list[str]:
        return list(self.tools or [])

    @field_validator("name", mode="before")
    @classmethod
    def coerce_name(cls, value: object) -> str:
        return normalize_agent_type_name(value)

    @classmethod
    def from_frontmatter(
        cls,
        *,
        name: str,
        frontmatter: AgentTypeFrontmatter,
        source_kind: AgentTypeSourceKind | str,
        source_ref: str | None = None,
        priority: int = 0,
        body: str | None = None,
    ) -> "AgentTypeDefinition":
        return cls(
            # Claude Code parity: identity comes only from the `name` frontmatter
            # field; the filename does not have to match. The squatting risk this
            # opens is closed downstream by the resolver's trust boundary
            # (MCP sources rejected, equal-rank conflicts fail closed) and by
            # source-qualified allow-list entries — not by rebinding the name here.
            name=frontmatter.name or name,
            source_name=name,
            description=frontmatter.description,
            tools=list(frontmatter.tools) if frontmatter.tools is not None else None,
            disallowed_tools=list(frontmatter.disallowed_tools),
            model=frontmatter.model,
            effort=frontmatter.effort,
            max_turns=frontmatter.max_turns,
            background=frontmatter.background,
            fork_context=frontmatter.context == AGENT_TYPE_CONTEXT_FORK,
            skills=list(frontmatter.skills),
            connectors=[dict(item) for item in frontmatter.connectors],
            permission_mode=frontmatter.permission_mode,
            hooks={event: [dict(entry) for entry in entries] for event, entries in frontmatter.hooks.items()},
            memory=frontmatter.memory,
            isolation=frontmatter.isolation,
            unsupported_settings=list(frontmatter.unsupported_settings),
            source_kind=AgentTypeSourceKind(source_kind),
            source_ref=source_ref,
            priority=priority,
            body=body,
        )

    def catalog_entry(self) -> Mapping[str, object]:
        """Model-facing listing entry. Never includes the body."""
        return {"name": self.name, "description": self.description or ""}

    def capability_entry(self) -> dict[str, object]:
        """Owner/model-facing run policy summary. Never includes the body."""
        return {
            "tools": self.declared_tools if not self.inherits_parent_tools else None,
            "inherits_parent_tools": self.inherits_parent_tools,
            "disallowed_tools": list(self.disallowed_tools),
            "model": self.model,
            "effort": self.effort,
            "max_turns": self.max_turns,
            "background": self.background,
            "fork_context": self.fork_context,
            "skills": list(self.skills),
            "connectors": [dict(item) for item in self.connectors],
            "permission_mode": self.permission_mode,
            "hooks": {
                event: [{"matcher": entry.get("matcher"), "tool": entry.get("tool")} for entry in entries]
                for event, entries in self.hooks.items()
            },
            "memory": self.memory,
            "isolation": self.isolation,
            "unsupported_settings": list(self.unsupported_settings),
        }


# ===========================================================================
# Processor binding profile
# ===========================================================================


# The Skill profile key this profile migrated away from. Presence of this key in
# a `skills` block is what marks a config as pre-split (see
# ``ProcessorAgentProfile.from_processor_config``).
LEGACY_SKILL_PROFILE_ALLOW_KEY = "allowed_fork_agents"


def normalize_fork_agent_allow_list(value: object) -> list[str]:
    """Normalize allow-list entries to ``name`` or ``source:name``, de-duplicated.

    Qualification exists because agent type identity comes from the definition's
    ``name`` frontmatter field, so a higher-precedence source can claim a name the
    owner had a different definition in mind for. Qualifying pins the approval to
    one source.

    Module-level so the profile validator and the owner-facing request schemas
    share one normalizer rather than drifting into two spellings of "approved".

    Raises ``ValueError`` on an unknown source prefix or a malformed name: silently
    widening an owner allow-list is worse than failing.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for item in _coerce_string_list(value):
        text = str(item).strip()
        prefix = ""
        if ":" in text:
            raw_prefix, _, remainder = text.partition(":")
            kind = AgentTypeSourceKind(raw_prefix.strip().lower())
            if kind is AgentTypeSourceKind.INLINE:
                # Inline definitions are admitted by `allow_inline_definitions`,
                # never by name: an allow-list entry for them is meaningless.
                raise ValueError("inline definitions cannot be approved by allow-list entry")
            prefix = f"{kind.value}:"
            text = remainder.strip()
        entry = f"{prefix}{normalize_agent_type_name(text)}"
        if entry not in seen:
            seen.add(entry)
            normalized.append(entry)
    return normalized


class ProcessorAgentProfile(BaseModel):
    """Processor-owned subagent activation and fork-approval profile.

    Lives at ``ProcessorUnit.config["agents"]`` and owns two decisions:

        enabled              may this processor use the `subagent` surface at all
        allowed_fork_agents  which agent types it may fork into

    Why ``allowed_fork_agents`` lives here and is shared, while ``enabled`` is not
    shared with ``ProcessorSkillProfile``:

    Two doors reach the same fork runner — the `subagent` tool, and a
    ``context: fork`` Skill whose ``agent:`` frontmatter names a type. "Which
    agent types may run on this processor" is genuinely one decision for both, so
    it has exactly one owner (this field) and the Skill path reads it rather than
    keeping a second copy. Splitting it would let an owner approve a type at one
    door and not the other, so the same worker would run or not depending on how
    it was reached.

    ``enabled`` is a different question, and hosting it on the Skill profile was a
    defect: that flag is written as a function of how many Skills are bound, so
    binding zero Skills silently disabled subagents and binding one silently
    enabled them. Each door owns its own on/off switch —
    ``skills.execution_modes.fork`` for the Skill path, ``enabled`` here — while
    the approval list stays shared.

    ``enabled`` and ``allowed_fork_agents`` are independent on purpose. Both
    mixed states are meaningful: enabled with an empty roster is "surface on,
    nothing approved yet", and disabled with a populated roster lets an owner cut
    the surface without discarding their approvals.
    """

    enabled: bool = False
    # An empty list approves nothing. Turning the surface on must not implicitly
    # approve every discovered type, so this stays a separate, explicit decision.
    allowed_fork_agents: list[str] = Field(default_factory=list)
    # Nesting depth a worker chain may reach (Claude Code default: 3 below main).
    max_depth: int = Field(default=3, ge=1, le=10)
    # Active worker executions this user may have at once (Claude Code default: 20).
    max_concurrent_workers: int = Field(default=20, ge=1, le=100)
    # Whether `spawn` may carry an inline definition (`--agents` parity). Off by
    # default: an inline body replaces the processor system prompt for the run.
    allow_inline_definitions: bool = False
    # Whether `spawn` runs in the background unless the call says otherwise.
    default_background: bool = False

    model_config = ConfigDict(use_enum_values=True, extra="forbid")

    @field_validator("allowed_fork_agents", mode="before")
    @classmethod
    def coerce_allowed_fork_agents(cls, value: object) -> list[str]:
        return normalize_fork_agent_allow_list(value)

    @classmethod
    def from_processor_config(
        cls, config: Mapping[str, object] | None
    ) -> "ProcessorAgentProfile":
        """Build the profile from a ProcessorUnit config.

        Falls back to a pre-split ``skills`` block that declares
        ``allowed_fork_agents``. Before this profile existed the subagent surface
        read the Skill profile, so such a config is an owner who configured
        subagents there, and both of their values are adopted verbatim to keep a
        previously working processor working.

        A config *without* the legacy key gets ``enabled=False`` regardless of
        Skill state. That is the coupling this split removes: Skill bindings must
        no longer decide whether subagents run.
        """
        # A non-mapping root is an absent profile, not a malformed one: nothing was
        # declared, so the surface stays closed.
        root: Mapping[str, object] = config if isinstance(config, Mapping) else {}

        raw = root.get("agents")
        if raw is not None and not isinstance(raw, Mapping):
            # A non-mapping `agents` value *is* malformed. Route it through
            # model_validate so callers get a ValidationError they already handle,
            # rather than a raw TypeError from dict() that escapes them entirely.
            return cls.model_validate(raw)

        data: dict[str, object] = dict(raw or {})
        if not data:
            legacy = root.get("skills")
            if isinstance(legacy, Mapping) and LEGACY_SKILL_PROFILE_ALLOW_KEY in legacy:
                data = {
                    "enabled": bool(legacy.get("enabled", False)),
                    "allowed_fork_agents": legacy.get(LEGACY_SKILL_PROFILE_ALLOW_KEY) or [],
                }
        return cls.model_validate(data)

    def to_processor_config_fragment(self) -> dict[str, object]:
        return {"agents": self.model_dump(mode="json")}


def _coerce_string_list(value: object) -> list[str]:
    """Accept a list/tuple/set, or a whitespace/comma separated string.

    Mirrors ``core.skills.contracts._coerce_string_list``. Declared locally rather
    than imported because ``core.skills.__init__`` eagerly imports
    ``core.skills.execution``, which imports this package — importing from the
    Skill contracts here would close that cycle.
    """
    if value is None:
        return []
    if isinstance(value, str):
        raw_items: list[object] = list(re.split(r"[\s,]+", value))
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif isinstance(value, Iterable):
        raw_items = list(value)
    else:
        raw_items = [value]
    result: list[str] = []
    for item in raw_items:
        text = str(item).strip()
        if text:
            result.append(text)
    return result
