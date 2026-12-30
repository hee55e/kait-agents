"""Versioned Skill context directive sets.

Mirrors ``ai_profile_filter/directives``: v1 is frozen verbatim (the rollback
target) and every later version is a plain readable module. A processor pins a
version through ``config["skills"]["directive_version"]``; anything unknown
falls back to the default rather than failing a turn.

A version defines named pieces, not one blob, because the filter emits them
conditionally: the catalog preamble and stance always travel with the catalog,
the search guidance travels only when ``skill_search`` is hard-bound, and the
external-install and lifecycle pieces only when ``skill_manage`` is.
"""

from __future__ import annotations

from typing import Any

from . import v1, v2

DEFAULT_SKILL_DIRECTIVE_VERSION = "v2"

_VERSIONS = {
    "v1": v1,
    "v2": v2,
}

#: Every directive name a version module must define.
DIRECTIVE_NAMES = (
    "CATALOG_PREAMBLE",
    "CATALOG_STANCE",
    "SEARCH_GUIDANCE",
    "EXTERNAL_SKILL_GUIDANCE",
    "LIFECYCLE_GUIDANCE",
)


def available_versions() -> tuple[str, ...]:
    """Known directive-set versions, oldest first."""

    return tuple(_VERSIONS)


def normalize_skill_directive_version(value: Any) -> str:
    """Map an arbitrary config value onto a known version."""

    candidate = str(value or "").strip().lower()
    return candidate if candidate in _VERSIONS else DEFAULT_SKILL_DIRECTIVE_VERSION


def resolve_skill_directives(version: Any = None) -> dict[str, str]:
    """Return the directive mapping for ``version`` (default when unknown)."""

    module = _VERSIONS[normalize_skill_directive_version(version)]
    return {name: getattr(module, name) for name in DIRECTIVE_NAMES}


def render_catalog_header(directives: dict[str, str]) -> str:
    """Opening of the ``<available_skills>`` block.

    v1 has an empty preamble and renders exactly the stance; later versions
    prepend the bound-subset preamble as its own paragraph.
    """

    preamble = (directives.get("CATALOG_PREAMBLE") or "").strip()
    stance = directives["CATALOG_STANCE"]
    body = f"{preamble}\n\n{stance}" if preamble else stance
    return f"<available_skills>\n{body}\n"


def render_search_tool_directive(directives: dict[str, str], *, include_manage: bool) -> str:
    """The ``<skill_search_tool>`` block, with manage-only pieces gated."""

    blocks = [directives["SEARCH_GUIDANCE"]]
    if include_manage:
        for name in ("EXTERNAL_SKILL_GUIDANCE", "LIFECYCLE_GUIDANCE"):
            piece = (directives.get(name) or "").strip()
            if piece:
                blocks.append(piece)
    return "<skill_search_tool>\n" + "\n\n".join(blocks) + "\n</skill_search_tool>"


def search_tool_projection_version(version: Any = None) -> str:
    """Stable metadata tag for the rendered search directive."""

    return f"skill-search-tool-{normalize_skill_directive_version(version)}"


def catalog_projection_version(version: Any = None) -> str:
    """Stable metadata tag for the rendered catalog block."""

    return f"skill-catalog-{normalize_skill_directive_version(version)}"


__all__ = [
    "DEFAULT_SKILL_DIRECTIVE_VERSION",
    "DIRECTIVE_NAMES",
    "available_versions",
    "catalog_projection_version",
    "normalize_skill_directive_version",
    "render_catalog_header",
    "render_search_tool_directive",
    "resolve_skill_directives",
    "search_tool_projection_version",
    "v1",
    "v2",
]
