"""Server-owned tool exposure narrowing.

A narrowing is an immutable allow-list computed by the server when it starts a
derived execution (today: a subagent worker). It can only *remove* tools from
what the processor would otherwise expose; it never grants. Every gate that
decides whether a tool is visible or executable consults it independently:

    exposure     LLM tool binding (static + dynamic)
    redemption   Tool Fold fresh-authority revalidation
    dispatch     recursion batch validation (``_build_validated_tool_task``)
    execution    Tool Executor authorization pipeline

Checking at each gate is deliberate. Persisted ``processor.allowed_tools``,
``config.tools`` mirrors, and implicit surface bindings (``skill_manage``,
``invoke_skill``, ``subagent``) are re-derived at several of these points, so a
single narrowed list would silently widen again downstream.

The narrowing travels as a plain JSON payload under
``SERVER_OWNED_TOOL_NARROWING_KEY`` in pipeline state, the invocation-local
processor config, and the tool execution context. A payload found in a
persisted processor config can therefore only narrow the run further, which is
the intended fail-safe direction.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final

from kait_os_main.tools.allowed_tools import is_tool_name_allowed, normalize_allowed_tool_names

SERVER_OWNED_TOOL_NARROWING_KEY: Final[str] = "_server_owned_tool_narrowing"
TOOL_NARROWING_SCHEMA: Final[str] = "kait.tool_exposure_narrowing.v1"


class ToolExposureNarrowingError(ValueError):
    """A narrowing payload was present but malformed."""


@dataclass(frozen=True)
class ToolExposureNarrowing:
    """Immutable allow-list. An empty ``allowed`` admits no tool at all."""

    allowed: tuple[str, ...]
    owner: str

    def admits(self, tool_name: str | None) -> bool:
        if not self.allowed:
            return False
        return is_tool_name_allowed(tool_name, list(self.allowed))

    def narrow(self, names: Iterable[Any]) -> list[str]:
        return [name for name in normalize_allowed_tool_names(list(names)) if self.admits(name)]

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": TOOL_NARROWING_SCHEMA,
            "owner": self.owner,
            "allowed": list(self.allowed),
        }

    @classmethod
    def build(cls, *, allowed: Iterable[Any], owner: str) -> "ToolExposureNarrowing":
        owner_text = str(owner or "").strip()
        if not owner_text:
            raise ToolExposureNarrowingError("narrowing owner is required")
        return cls(allowed=tuple(normalize_allowed_tool_names(list(allowed))), owner=owner_text)

    @classmethod
    def from_payload(cls, value: Any) -> "ToolExposureNarrowing | None":
        if value is None:
            return None
        if isinstance(value, ToolExposureNarrowing):
            return value
        if not isinstance(value, Mapping):
            raise ToolExposureNarrowingError("narrowing payload must be an object")
        if value.get("schema") != TOOL_NARROWING_SCHEMA:
            raise ToolExposureNarrowingError("unsupported narrowing schema")
        allowed = value.get("allowed")
        if not isinstance(allowed, (list, tuple)):
            raise ToolExposureNarrowingError("narrowing allowed list must be a list")
        return cls.build(allowed=allowed, owner=str(value.get("owner") or ""))


# An authenticated runner may narrow the whole invocation, including nested
# dispatch, without serializing an authority marker into user input.
execution_tool_narrowing: ContextVar[ToolExposureNarrowing | None] = ContextVar(
    "execution_tool_narrowing", default=None,
)


def _payload_from_source(source: Any) -> Any:
    if source is None:
        return None
    if isinstance(source, Mapping):
        return source.get(SERVER_OWNED_TOOL_NARROWING_KEY)
    config = getattr(source, "config", None)
    if isinstance(config, Mapping):
        return config.get(SERVER_OWNED_TOOL_NARROWING_KEY)
    return None


def resolve_tool_exposure_narrowing(*sources: Any) -> ToolExposureNarrowing | None:
    """Return the *intersection* of every narrowing carried by the sources.

    Sources may be mappings (pipeline state, tool execution context, a config
    dict) or processor-like objects (``.config``). When several carry a payload
    they are all applied: a tool is admitted only if every present narrowing
    admits it, so a less restrictive copy can never override an inherited
    restriction. A malformed payload raises rather than being ignored, because
    ignoring it would widen.
    """
    bound = execution_tool_narrowing.get()
    found: list[ToolExposureNarrowing] = [] if bound is None else [bound]
    for source in sources:
        payload = _payload_from_source(source)
        if payload is None:
            continue
        narrowing = ToolExposureNarrowing.from_payload(payload)
        if narrowing is not None:
            found.append(narrowing)
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    allowed = [name for name in found[0].allowed if all(other.admits(name) for other in found[1:])]
    owners = "+".join(dict.fromkeys(item.owner for item in found))
    return ToolExposureNarrowing(allowed=tuple(allowed), owner=owners)


def narrow_tool_names(names: Iterable[Any], narrowing: ToolExposureNarrowing | None) -> list[str]:
    normalized = normalize_allowed_tool_names(list(names))
    if narrowing is None:
        return normalized
    return narrowing.narrow(normalized)


__all__ = [
    "SERVER_OWNED_TOOL_NARROWING_KEY",
    "TOOL_NARROWING_SCHEMA",
    "ToolExposureNarrowing",
    "ToolExposureNarrowingError",
    "narrow_tool_names",
    "resolve_tool_exposure_narrowing",
]
