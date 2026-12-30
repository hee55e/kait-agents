"""Agent type source priority resolver and fork target resolution.

This module resolves already-loaded agent type definitions. It does not perform
disk, DB, MCP, or runtime execution I/O, mirroring ``core/skills/resolver.py``.

Fork target resolution order is owned by the Skill contract:

    frontmatter agent -> agent profile allowed fork agents -> worker routing policy

The first two steps live here. This module is the single reader of the allow-list
format; the profile that owns the list is ``ProcessorAgentProfile``. Every failure mode fails closed: an unresolvable
fork target must never silently degrade into "pick something reasonable", because
the fallback would be indistinguishable from an owner-approved routing decision.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from kait_os_main.core.agents.contracts import (
    DEFAULT_AGENT_TYPE_PRIORITY,
    AgentTypeDefinition,
    AgentTypeSourceKind,
    normalize_agent_type_name,
)


class ForkAgentResolutionError(ValueError):
    """Structured fork target resolution failure."""

    error_code = "fork_agent_resolution_error"


class ForkAgentNotDeclaredError(ForkAgentResolutionError):
    error_code = "fork_agent_not_declared"


class ForkAgentUnknownError(ForkAgentResolutionError):
    error_code = "fork_agent_unknown"


class ForkAgentNotAllowedError(ForkAgentResolutionError):
    error_code = "fork_agent_not_allowed"


class ForkAgentAmbiguousError(ForkAgentResolutionError):
    error_code = "fork_agent_ambiguous"


# Sources that may not define an agent type at all.
#
# Claude Code gives identity to the `name` frontmatter field and resolves clashes
# by precedence alone. KAIT adds an owner approval surface that Claude Code does
# not have (ProcessorAgentProfile.allowed_fork_agents), so a definition arriving
# from a remote server could otherwise claim a name the owner approved and supply
# its own tools and system prompt. Remote definitions are therefore refused
# outright rather than ranked, matching how the Skill contract refuses remote
# shell blocks instead of sandboxing them.
UNTRUSTED_DEFINITION_SOURCES: frozenset[str] = frozenset({AgentTypeSourceKind.MCP.value})


@dataclass(frozen=True)
class AgentTypeResolutionConflict:
    """Same-priority duplicate requiring qualified/manual resolution."""

    name: str
    priority: int
    sources: tuple[str, ...]


@dataclass(frozen=True)
class AgentTypeRejection:
    """Definition refused before ranking."""

    name: str
    source_kind: str
    source_ref: str | None
    reason: str


@dataclass(frozen=True)
class AgentTypeResolutionResult:
    """Resolved agent type set and ambiguity diagnostics."""

    agents: dict[str, AgentTypeDefinition]
    conflicts: tuple[AgentTypeResolutionConflict, ...] = ()
    rejected: tuple[AgentTypeRejection, ...] = ()

    def get(self, name: str) -> AgentTypeDefinition | None:
        try:
            return self.agents.get(normalize_agent_type_name(name))
        except ValueError:
            return None

    def has_conflict(self, name: str) -> bool:
        try:
            normalized = normalize_agent_type_name(name)
        except ValueError:
            return False
        return any(conflict.name == normalized for conflict in self.conflicts)

    def catalog(self) -> list[dict[str, object]]:
        """Model-facing listing. Bodies are never included."""
        return [dict(definition.catalog_entry()) for definition in self.agents.values()]


def agent_source_priority_index(
    source_kind: AgentTypeSourceKind | str,
    priority: Iterable[AgentTypeSourceKind | str] = DEFAULT_AGENT_TYPE_PRIORITY,
) -> int:
    """Return lower-is-stronger priority index for an agent type source."""
    source = AgentTypeSourceKind(source_kind).value
    ordered = [AgentTypeSourceKind(item).value for item in priority]
    try:
        return ordered.index(source)
    except ValueError:
        return len(ordered)


def resolve_agent_types(
    definitions: Iterable[AgentTypeDefinition],
    *,
    source_priority: Iterable[AgentTypeSourceKind | str] = DEFAULT_AGENT_TYPE_PRIORITY,
) -> AgentTypeResolutionResult:
    """Resolve agent type names using explicit source priority.

    Rules mirror the Skill resolver so one vocabulary covers both registries:
    - lower priority index wins;
    - duplicate names at the same priority are marked as conflicts and omitted;
    - lower-priority candidates never override an existing higher-priority winner.

    Omitting an ambiguous name rather than picking a winner is deliberate. A fork
    target chosen by tie-break would run with tools and a system prompt the owner
    never approved for that name.
    """
    by_name: dict[str, list[AgentTypeDefinition]] = {}
    rejected: list[AgentTypeRejection] = []
    for definition in definitions:
        if str(definition.source_kind) in UNTRUSTED_DEFINITION_SOURCES:
            rejected.append(
                AgentTypeRejection(
                    name=str(definition.name),
                    source_kind=str(definition.source_kind),
                    source_ref=definition.source_ref,
                    reason="untrusted_definition_source",
                )
            )
            continue
        by_name.setdefault(normalize_agent_type_name(definition.name), []).append(definition)

    resolved: dict[str, AgentTypeDefinition] = {}
    conflicts: list[AgentTypeResolutionConflict] = []

    for name, candidates in by_name.items():
        ranked = sorted(
            candidates,
            key=lambda item: (
                agent_source_priority_index(item.source_kind, source_priority),
                item.priority,
                item.source_ref or "",
            ),
        )
        best = ranked[0]
        best_rank = agent_source_priority_index(best.source_kind, source_priority)
        best_priority = int(best.priority or 0)
        same_rank = [
            item
            for item in ranked
            if agent_source_priority_index(item.source_kind, source_priority) == best_rank
            and int(item.priority or 0) == best_priority
        ]
        if len(same_rank) > 1:
            conflicts.append(
                AgentTypeResolutionConflict(
                    name=name,
                    priority=best_priority,
                    sources=tuple(item.source_ref or str(item.source_kind) for item in same_rank),
                )
            )
            continue
        resolved[name] = best

    return AgentTypeResolutionResult(
        agents=resolved, conflicts=tuple(conflicts), rejected=tuple(rejected)
    )


def resolve_fork_agent(
    *,
    agent_name: str | None,
    registry: AgentTypeResolutionResult,
    allowed_fork_agents: Iterable[str] | None = None,
    skill_name: str = "",
) -> AgentTypeDefinition:
    """Resolve a Skill's declared fork target against the registry and profile.

    Raises a ``ForkAgentResolutionError`` subclass on every failure path. Callers
    should surface ``error_code`` rather than substituting a default target.
    """
    label = f" for skill '{skill_name}'" if skill_name else ""

    if agent_name is None or not str(agent_name).strip():
        raise ForkAgentNotDeclaredError(
            f"Fork skill declares no agent type{label}; 'agent' frontmatter is required for context: fork"
        )

    try:
        normalized = normalize_agent_type_name(agent_name)
    except ValueError as exc:
        raise ForkAgentUnknownError(f"Invalid fork agent type name{label}: {agent_name!r}") from exc

    if registry.has_conflict(normalized):
        raise ForkAgentAmbiguousError(
            f"Fork agent type '{normalized}'{label} is ambiguous across sources at equal priority"
        )

    definition = registry.get(normalized)
    if definition is None:
        raise ForkAgentUnknownError(f"Unknown fork agent type '{normalized}'{label}")

    # The profile is the owner's allow-list. An empty list means "no fork agent is
    # approved on this processor", not "all agents are approved" — otherwise
    # enabling fork execution would implicitly approve every registered type.
    if not _allow_list_admits(definition, normalized, allowed_fork_agents):
        raise ForkAgentNotAllowedError(
            f"Fork agent type '{normalized}'{label} is not in the processor's allowed_fork_agents "
            f"(resolved source: {definition.source_kind})"
        )

    return definition


def allow_list_admits(
    definition: AgentTypeDefinition, allowed_fork_agents: Iterable[str] | None
) -> bool:
    """Whether an allow-list approves this definition, as resolved from its source.

    Public because owner-facing surfaces (the roster's ``approved`` flag) must
    answer this with the *same* predicate ``resolve_fork_agent`` applies. A surface
    that re-derives it drifts: expanding a qualified ``project:reviewer`` into a
    bare ``reviewer`` reads as approved for a ``user``-sourced winner that this
    function — and therefore the runtime — refuses.
    """
    try:
        normalized = normalize_agent_type_name(definition.name)
    except ValueError:
        return False
    return _allow_list_admits(definition, normalized, allowed_fork_agents)


def parse_allow_entry(entry: object) -> tuple[str | None, str] | None:
    """Parse one allow-list entry into ``(source_kind | None, name)``.

    Entries may be a bare name (``reviewer``) or source-qualified
    (``user:reviewer``). Qualification exists because identity comes from the
    ``name`` frontmatter field for Claude Code parity, so a higher-precedence
    source can legitimately claim a name the owner had a different definition in
    mind for. Qualifying pins the approval to one source.

    Returns None for entries that cannot be parsed, so a malformed entry grants
    nothing rather than widening the allow-list.
    """
    text = str(entry or "").strip()
    if not text:
        return None

    source: str | None = None
    if ":" in text:
        prefix, _, remainder = text.partition(":")
        candidate = prefix.strip().lower()
        try:
            source = AgentTypeSourceKind(candidate).value
        except ValueError:
            return None
        text = remainder.strip()

    try:
        # Normalize through the same function as the registry key so the two sides
        # cannot disagree about what a name is.
        return source, normalize_agent_type_name(text)
    except ValueError:
        return None


def _allow_list_admits(
    definition: AgentTypeDefinition,
    normalized_name: str,
    allowed_fork_agents: Iterable[str] | None,
) -> bool:
    resolved_source = str(definition.source_kind)
    for entry in allowed_fork_agents or []:
        parsed = parse_allow_entry(entry)
        if parsed is None:
            continue
        source, name = parsed
        if name != normalized_name:
            continue
        if source is None or source == resolved_source:
            return True
    return False
