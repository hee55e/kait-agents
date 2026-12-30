"""Versioned AI-profile directive sets.

The operating scaffold that precedes every AI profile is versioned so the previous
behaviour is never lost: v1 is frozen verbatim and can be selected again, and every
version is a plain module that can be read directly. A processor may pin a version
through ``config["ai_profile_filter"]["directive_version"]``; anything unknown falls
back to the default rather than failing a turn.
"""

from __future__ import annotations

from typing import Any

from . import v1, v2, v3, v4, v5, v6, v7, v8

DEFAULT_DIRECTIVE_VERSION = "v8"

_VERSIONS = {
    "v1": v1,
    "v2": v2,
    "v3": v3,
    "v4": v4,
    "v5": v5,
    "v6": v6,
    "v7": v7,
    "v8": v8,
}

#: Every directive name a version module must define.
DIRECTIVE_NAMES = (
    "IDENTITY_AGENCY_DIRECTIVE",
    "CONTEXT_AWARENESS_DIRECTIVE",
    "CONVERSATIONAL_PRESENCE_DIRECTIVE",
    "INTERACTION_CONTINUITY_DIRECTIVE",
    "WORKSTREAM_AWARENESS_DIRECTIVE",
    "OUTCOME_DISCIPLINE_DIRECTIVE",
)


def available_versions() -> tuple[str, ...]:
    """Known directive-set versions, oldest first."""

    return tuple(_VERSIONS)


def normalize_directive_version(value: Any) -> str:
    """Map an arbitrary config value onto a known version."""

    candidate = str(value or "").strip().lower()
    return candidate if candidate in _VERSIONS else DEFAULT_DIRECTIVE_VERSION


def resolve_directives(version: Any = None) -> dict[str, str]:
    """Return the directive mapping for ``version`` (default when unknown)."""

    module = _VERSIONS[normalize_directive_version(version)]
    return {name: getattr(module, name) for name in DIRECTIVE_NAMES}


__all__ = [
    "DEFAULT_DIRECTIVE_VERSION",
    "DIRECTIVE_NAMES",
    "available_versions",
    "normalize_directive_version",
    "resolve_directives",
    "v1",
    "v2",
    "v3",
    "v4",
    "v5",
    "v6",
    "v7",
    "v8",
]
