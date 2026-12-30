from __future__ import annotations

from typing import Any, Literal

ContextProjection = Literal["content", "index", "none"]
ProjectionScope = Literal["all", "content", "index", "none", "visible", "hidden"]

CONTEXT_PROJECTION_CONTENT: ContextProjection = "content"
CONTEXT_PROJECTION_INDEX: ContextProjection = "index"
CONTEXT_PROJECTION_NONE: ContextProjection = "none"
CONTEXT_PROJECTION_VALUES: tuple[ContextProjection, ...] = (
    CONTEXT_PROJECTION_CONTENT,
    CONTEXT_PROJECTION_INDEX,
    CONTEXT_PROJECTION_NONE,
)
PROJECTION_SCOPE_ALL: ProjectionScope = "all"
PROJECTION_SCOPE_VISIBLE: ProjectionScope = "visible"
PROJECTION_SCOPE_HIDDEN: ProjectionScope = "hidden"
PROJECTION_SCOPE_VALUES: tuple[ProjectionScope, ...] = (
    PROJECTION_SCOPE_ALL,
    CONTEXT_PROJECTION_CONTENT,
    CONTEXT_PROJECTION_INDEX,
    CONTEXT_PROJECTION_NONE,
    PROJECTION_SCOPE_VISIBLE,
    PROJECTION_SCOPE_HIDDEN,
)

_TRUE_TOKENS = {"1", "true", "t", "yes", "y"}
_FALSE_TOKENS = {"0", "false", "f", "no", "n"}
_CONTEXT_PROJECTION_ALIASES: dict[str, ContextProjection] = {
    "content": CONTEXT_PROJECTION_CONTENT,
    "index": CONTEXT_PROJECTION_INDEX,
    "none": CONTEXT_PROJECTION_NONE,
}
_CONTEXT_PROJECTION_OBJECT_KEYS = (
    "context_projection",
    "projection",
    "value",
    "content",
)


def context_projection_from_is_on(is_on: Any) -> ContextProjection:
    return CONTEXT_PROJECTION_CONTENT if bool(is_on) else CONTEXT_PROJECTION_INDEX


def is_on_from_context_projection(context_projection: Any) -> bool:
    return normalize_context_projection(context_projection) == CONTEXT_PROJECTION_CONTENT


def _coerce_context_projection_token(value: Any) -> ContextProjection | None:
    token = str(value).strip().lower().replace(" ", "_")
    if not token:
        return None
    return _CONTEXT_PROJECTION_ALIASES.get(token)


def coerce_context_projection(value: Any) -> ContextProjection | None:
    if value is None:
        return None
    if isinstance(value, dict):
        candidates: list[ContextProjection] = []
        for key in _CONTEXT_PROJECTION_OBJECT_KEYS:
            if key not in value:
                continue
            candidate = coerce_context_projection(value.get(key))
            if candidate is not None and candidate not in candidates:
                candidates.append(candidate)
        return candidates[0] if len(candidates) == 1 else None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None
    return _coerce_context_projection_token(value)


def coerce_boolish(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    token = str(value).strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    return None


def normalize_context_projection(
    value: Any = None,
    *,
    is_on: Any = None,
    default: ContextProjection = CONTEXT_PROJECTION_INDEX,
) -> ContextProjection:
    explicit = coerce_context_projection(value)
    if explicit is not None:
        return explicit
    parsed_is_on = coerce_boolish(is_on)
    if parsed_is_on is not None:
        return context_projection_from_is_on(parsed_is_on)
    if default not in CONTEXT_PROJECTION_VALUES:
        return CONTEXT_PROJECTION_INDEX
    return default



def coerce_projection_scope(value: Any) -> ProjectionScope | None:
    if value is None:
        return None
    token = str(value).strip().lower().replace(" ", "_")
    if token == "":
        return None
    if token in PROJECTION_SCOPE_VALUES:
        return token  # type: ignore[return-value]
    return None


def normalize_projection_scope(value: Any = None, *, default: ProjectionScope = PROJECTION_SCOPE_ALL) -> ProjectionScope:
    explicit = coerce_projection_scope(value)
    if explicit is not None:
        return explicit
    return default if default in PROJECTION_SCOPE_VALUES else PROJECTION_SCOPE_ALL


def context_projection_matches_scope(
    context_projection: Any,
    projection_scope: Any = PROJECTION_SCOPE_ALL,
    *,
    is_on: Any = None,
) -> bool:
    projection = normalize_context_projection(context_projection, is_on=is_on)
    scope = normalize_projection_scope(projection_scope)
    if scope == PROJECTION_SCOPE_ALL:
        return True
    if scope == PROJECTION_SCOPE_VISIBLE:
        return projection in {CONTEXT_PROJECTION_CONTENT, CONTEXT_PROJECTION_INDEX}
    if scope == PROJECTION_SCOPE_HIDDEN:
        return projection == CONTEXT_PROJECTION_NONE
    return projection == scope

def is_context_content_projection(value: Any, *, is_on: Any = None) -> bool:
    return normalize_context_projection(value, is_on=is_on) == CONTEXT_PROJECTION_CONTENT


def is_context_index_visible_projection(value: Any, *, is_on: Any = None) -> bool:
    return normalize_context_projection(value, is_on=is_on) in {CONTEXT_PROJECTION_CONTENT, CONTEXT_PROJECTION_INDEX}


__all__ = [
    "ContextProjection",
    "ProjectionScope",
    "CONTEXT_PROJECTION_CONTENT",
    "CONTEXT_PROJECTION_INDEX",
    "CONTEXT_PROJECTION_NONE",
    "CONTEXT_PROJECTION_VALUES",
    "PROJECTION_SCOPE_ALL",
    "PROJECTION_SCOPE_VISIBLE",
    "PROJECTION_SCOPE_HIDDEN",
    "PROJECTION_SCOPE_VALUES",
    "coerce_boolish",
    "coerce_context_projection",
    "coerce_projection_scope",
    "context_projection_from_is_on",
    "context_projection_matches_scope",
    "is_context_content_projection",
    "is_context_index_visible_projection",
    "is_on_from_context_projection",
    "normalize_context_projection",
    "normalize_projection_scope",
]
