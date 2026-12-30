from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import ProjectionBudget

_ALLOWED_CACHE_SCOPES = {"run_cache"}


def _normalize_string_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set, frozenset)):
        values = list(value)
    else:
        return ()
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return tuple(normalized)


def _read_manifest_extra(manifest_model: Any, key: str) -> Any:
    if manifest_model is None:
        return None
    if isinstance(manifest_model, dict):
        return manifest_model.get(key)
    value = getattr(manifest_model, key, None)
    if value is not None:
        return value
    model_extra = getattr(manifest_model, "model_extra", None)
    if isinstance(model_extra, dict):
        return model_extra.get(key)
    return None


@dataclass(frozen=True, slots=True)
class MaterializedProjectionPolicy:
    enabled: bool = False
    revision_dependencies: tuple[str, ...] = field(default_factory=tuple)
    identity_dependencies: tuple[str, ...] = field(default_factory=tuple)
    query_dependencies: tuple[str, ...] = field(default_factory=tuple)
    projection_dependencies: tuple[str, ...] = field(default_factory=tuple)
    materializer_version: str = "v1"
    cache_scope: str = "run_cache"
    budget: ProjectionBudget = field(default_factory=ProjectionBudget)

    @property
    def should_bypass(self) -> bool:
        return not self.enabled


def get_materialized_projection_policy(manifest_model: Any) -> MaterializedProjectionPolicy:
    """Parse optional manifest materialized_projection block.

    Missing or invalid blocks intentionally resolve to disabled policy so existing
    filters keep their current execution behavior.
    """

    raw = _read_manifest_extra(manifest_model, "materialized_projection")
    if raw is None:
        return MaterializedProjectionPolicy()
    if not isinstance(raw, dict):
        model_dump = getattr(raw, "model_dump", None)
        if callable(model_dump):
            raw = model_dump()
    if not isinstance(raw, dict):
        return MaterializedProjectionPolicy()

    enabled = bool(raw.get("enabled", False))
    cache_scope = str(raw.get("cache_scope") or "run_cache").strip() or "run_cache"
    if cache_scope not in _ALLOWED_CACHE_SCOPES:
        cache_scope = "run_cache"

    budget_raw = raw.get("budget") if isinstance(raw.get("budget"), dict) else {}
    budget = ProjectionBudget(
        max_tokens=budget_raw.get("max_tokens"),
        overflow=str(budget_raw.get("overflow") or "truncate_middle"),
        chars_per_token=budget_raw.get("chars_per_token", 4),
    )

    materializer_version = str(raw.get("materializer_version") or "v1").strip() or "v1"

    return MaterializedProjectionPolicy(
        enabled=enabled,
        revision_dependencies=_normalize_string_list(raw.get("revision_dependencies")),
        identity_dependencies=_normalize_string_list(raw.get("identity_dependencies")),
        query_dependencies=_normalize_string_list(raw.get("query_dependencies")),
        projection_dependencies=_normalize_string_list(raw.get("projection_dependencies")),
        materializer_version=materializer_version,
        cache_scope=cache_scope,
        budget=budget,
    )


__all__ = ["MaterializedProjectionPolicy", "get_materialized_projection_policy"]
