"""Skill disclosure mode derived from authoritative hard-bound tool names.

Two disclosure states exist for the same Skill runtime:

- ``catalog``: the processor receives a compact Skill catalog in its system
  prompt and selects by name. This is the base contract: a Skill bound to a
  processor must be visible to the model that may invoke it.
- ``disabled``: the Skill profile is off.

``skill_search`` is an additional discovery tool, never a replacement for the
catalog. When it is hard-bound the filter appends a short directive telling the
model that the tool can look up Skills outside the bound set.

Mode is a *binding* fact, never a caller preference. It is derived only from
``ProcessorUnit.allowed_tools`` through the shared hard-bound resolver, so a
legacy ``config.tools`` mirror, an enabled Skill profile, or a request-supplied
signal can never create search authority.

The profile argument is the caller's already-validated ``ProcessorSkillProfile``.
Validation and its diagnostics stay with the caller so an invalid profile is
reported exactly as before instead of being flattened into ``disabled``.
"""

from __future__ import annotations

from typing import Any, Literal

from kait_os_main.core.skills.contracts import ProcessorSkillProfile
from kait_os_main.core.skills.directives import (
    DEFAULT_SKILL_DIRECTIVE_VERSION,
    normalize_skill_directive_version,
    render_search_tool_directive,
    resolve_skill_directives,
    search_tool_projection_version,
)
from kait_os_main.tools.allowed_tools import (
    is_tool_name_allowed,
    resolve_processor_hard_bound_tool_names,
)

SkillContextMode = Literal["catalog", "disabled"]

SEARCH_TOOL_NAME = "skill_search"
INVOKE_TOOL_NAME = "invoke_skill"

# Model-facing directive for the optional discovery tool, rendered from the
# default directive set with every manage-gated piece included. Deliberately
# fixed: no Skill names, counts, versions or dynamic candidates, so the
# provider-prefix bytes stay identical across turns and catalog churn cannot
# shift the prompt. The filter renders the same pieces conditionally per
# binding (external-install and lifecycle sentences only when skill_manage is
# hard-bound); this constant is the complete default rendering.
SEARCH_TOOL_DIRECTIVE = render_search_tool_directive(
    resolve_skill_directives(DEFAULT_SKILL_DIRECTIVE_VERSION), include_manage=True
)

SEARCH_TOOL_PROJECTION_VERSION = search_tool_projection_version(DEFAULT_SKILL_DIRECTIVE_VERSION)


def resolve_skill_directive_version(processor: Any) -> str:
    """Directive-set version pinned by the processor, else the default.

    Read from ``processor.config["skills"]["directive_version"]``. Unknown
    values fall back instead of failing a turn.
    """

    config = getattr(processor, "config", None)
    skills = config.get("skills") if isinstance(config, dict) else None
    raw = skills.get("directive_version") if isinstance(skills, dict) else None
    return normalize_skill_directive_version(raw)


def resolve_skill_context_mode(
    *,
    profile: ProcessorSkillProfile,
    processor: Any,
) -> SkillContextMode:
    """Return the disclosure mode for one processor.

    An enabled Skill profile always discloses its bound catalog. Binding
    ``skill_search`` alongside ``invoke_skill`` adds a tool; it does not remove
    the catalog, because a bound Skill the model cannot see is a bound Skill it
    cannot choose.
    """
    if not profile.enabled:
        return "disabled"
    return "catalog"


def skill_search_bound(processor: Any) -> bool:
    """Whether this processor may call the optional ``skill_search`` tool."""
    bound = resolve_processor_hard_bound_tool_names(processor)
    return is_tool_name_allowed(SEARCH_TOOL_NAME, bound)


def resolve_graph_skill_context_mode(processors: list[Any] | None) -> SkillContextMode:
    """Return the graph-level mode used for the preflight deferral signal.

    ``catalog`` when any execution-path processor enables the Skill profile: a
    shared request snapshot is then required, because that processor has a
    model-facing catalog to serve.
    """
    if not processors:
        return "disabled"

    for processor in processors:
        try:
            profile = ProcessorSkillProfile.from_processor_config(getattr(processor, "config", {}) or {})
        except Exception:
            # Fail closed to catalog: an unreadable profile keeps today's path.
            return "catalog"
        if profile.enabled:
            return "catalog"

    return "disabled"
