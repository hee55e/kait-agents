from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

CacheDecisionStatus = Literal["hit", "miss", "stale", "bypass", "fallback"]
FreshnessStatus = Literal["fresh", "stale", "refreshing", "unknown"]
ProjectionOverflowPolicy = Literal["truncate_middle", "error", "none"]


@dataclass(frozen=True, slots=True)
class RevisionDependency:
    """A compact source/index freshness token declared by a filter projection."""

    name: str
    value: Any
    source: str | None = None
    status: FreshnessStatus = "fresh"

    def __post_init__(self) -> None:
        normalized_name = str(self.name or "").strip()
        if not normalized_name:
            raise ValueError("revision dependency name must not be blank")
        object.__setattr__(self, "name", normalized_name)
        object.__setattr__(self, "source", str(self.source).strip() if self.source not in (None, "") else None)
        if self.status not in {"fresh", "stale", "refreshing", "unknown"}:
            object.__setattr__(self, "status", "unknown")

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "name": self.name,
            "value": self.value,
            "status": self.status,
        }
        if self.source:
            payload["source"] = self.source
        return payload


@dataclass(frozen=True, slots=True)
class RevisionVector:
    """Deterministically ordered revision dependencies."""

    dependencies: tuple[RevisionDependency, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.dependencies, key=lambda item: (item.name, item.source or "")))
        names = [item.name for item in ordered]
        if len(names) != len(set(names)):
            raise ValueError("revision dependency names must be unique within a vector")
        object.__setattr__(self, "dependencies", ordered)

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any], *, source: str | None = None) -> "RevisionVector":
        return cls(tuple(RevisionDependency(name=str(key), value=value, source=source) for key, value in values.items()))

    def to_payload(self) -> list[dict[str, Any]]:
        return [dependency.to_payload() for dependency in self.dependencies]

    @property
    def is_fresh(self) -> bool:
        return all(dependency.status == "fresh" for dependency in self.dependencies)


@dataclass(frozen=True, slots=True)
class ProjectionBudget:
    """Normalized token-budget policy for a materialized projection."""

    max_tokens: int | None = None
    overflow: ProjectionOverflowPolicy = "truncate_middle"
    chars_per_token: int = 4

    def __post_init__(self) -> None:
        max_tokens = self.max_tokens
        if max_tokens is not None:
            try:
                max_tokens = int(max_tokens)
            except (TypeError, ValueError):
                max_tokens = None
            if max_tokens is not None and max_tokens <= 0:
                max_tokens = None
        object.__setattr__(self, "max_tokens", max_tokens)
        if self.overflow not in {"truncate_middle", "error", "none"}:
            object.__setattr__(self, "overflow", "truncate_middle")
        chars_per_token = self.chars_per_token
        try:
            chars_per_token = int(chars_per_token)
        except (TypeError, ValueError):
            chars_per_token = 4
        object.__setattr__(self, "chars_per_token", max(1, chars_per_token))

    @property
    def max_chars(self) -> int | None:
        if self.max_tokens is None:
            return None
        return self.max_tokens * self.chars_per_token

    def to_payload(self) -> dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "overflow": self.overflow,
            "chars_per_token": self.chars_per_token,
        }


@dataclass(frozen=True, slots=True)
class ProjectionIdentity:
    """Stable identity dimensions for a projection cache entry."""

    filter_type: str
    processor_id: str | None = None
    user_id: str | None = None
    session_id: str | None = None
    ai_instance_id: str | None = None

    def __post_init__(self) -> None:
        filter_type = str(self.filter_type or "").strip()
        if not filter_type:
            raise ValueError("projection identity filter_type must not be blank")
        object.__setattr__(self, "filter_type", filter_type)
        for field_name in ("processor_id", "user_id", "session_id", "ai_instance_id"):
            value = getattr(self, field_name)
            object.__setattr__(self, field_name, str(value).strip() if value not in (None, "") else None)

    def to_payload(self) -> dict[str, Any]:
        return {
            "filter_type": self.filter_type,
            "processor_id": self.processor_id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
        }


@dataclass(frozen=True, slots=True)
class ProjectionMaterializationRequest:
    """Inputs required to build or look up a materialized projection."""

    identity: ProjectionIdentity
    revision_vector: RevisionVector
    budget: ProjectionBudget = field(default_factory=ProjectionBudget)
    query_fingerprint: str | None = None
    projection_fingerprint: str | None = None
    materializer_version: str = "v1"

    def to_key_payload(self) -> dict[str, Any]:
        return {
            "identity": self.identity.to_payload(),
            "revision_vector": self.revision_vector.to_payload(),
            "budget": self.budget.to_payload(),
            "query_fingerprint": self.query_fingerprint,
            "projection_fingerprint": self.projection_fingerprint,
            "materializer_version": self.materializer_version,
        }


@dataclass(frozen=True, slots=True)
class MaterializedProjection:
    """Prompt-ready projection plus provenance metadata."""

    content: Any
    context_part_type: str = "system_prompt"
    metadata: dict[str, Any] = field(default_factory=dict)
    revision_digest: str = ""
    budget: ProjectionBudget = field(default_factory=ProjectionBudget)
    materializer_version: str = "v1"
    estimated_tokens: int = 0
    truncated: bool = False
    freshness: FreshnessStatus = "fresh"

    def to_envelope(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "context_part_type": self.context_part_type,
            "metadata": dict(self.metadata),
            "revision_digest": self.revision_digest,
            "budget": self.budget.to_payload(),
            "materializer_version": self.materializer_version,
            "estimated_tokens": int(self.estimated_tokens),
            "truncated": bool(self.truncated),
            "freshness": self.freshness,
        }


@dataclass(frozen=True, slots=True)
class ProjectionCacheDecision:
    """Cache decision wrapper used by future builder integration hooks."""

    status: CacheDecisionStatus
    projection: MaterializedProjection | None = None
    reason: str | None = None

    @property
    def should_use_projection(self) -> bool:
        return self.status == "hit" and self.projection is not None and self.projection.freshness == "fresh"


__all__ = [
    "CacheDecisionStatus",
    "FreshnessStatus",
    "MaterializedProjection",
    "ProjectionBudget",
    "ProjectionCacheDecision",
    "ProjectionIdentity",
    "ProjectionMaterializationRequest",
    "ProjectionOverflowPolicy",
    "RevisionDependency",
    "RevisionVector",
]
