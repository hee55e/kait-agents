"""Scope-aware embedding identity resolution.

One place decides *which* embedding identity (provider, model, dimension) a RAG
scope uses, so that every scope — corpus, session, repo, and whatever comes
later — answers that question the same way instead of each reading
``Config.EMBEDDING_PROVIDER`` directly.

Two layers, deliberately separate:

* **Physical (collection name).** Chroma fixes a collection's dimension at
  creation, and vectors from different models are not in the same coordinate
  space, so mixing them in one collection silently corrupts search. The
  embedding identity therefore belongs in the collection name.
* **Logical (metadata ``where``).** Which user, processor or AI instance a row
  belongs to is a filter, not a partition. Corpus already stores ``user_id`` and
  ``processor_id`` as metadata for exactly this reason.

That split is why an axis value (user/AI/processor) does not need to appear in
the collection name: two scopes sharing a model share a collection and are told
apart by metadata; two scopes with different models get different fingerprints
and separate automatically.

Scope axes by RAG surface (Owner direction, 2026-12-07):

===========  ==========  ==============================================
RAG scope    axis        meaning
===========  ==========  ==============================================
corpus       ``process`` one global setting (current behaviour)
session      ``ai``      per AI instance (``ai_instance_id``)
repo         ``user``    per user (``user_id``)
===========  ==========  ==============================================

Resolution order: a stored per-scope override (``core.embedding_direct
.scope_settings``) wins; otherwise the process-wide configuration is used. A
scope with no override row resolves to exactly the identity it resolved to
before the store existed, which is what keeps every existing collection name —
including ``kait_corpus_431bd6ce`` and its 69,958 vectors — byte-identical. That
is a compatibility requirement, not an accident: the fingerprint is derived from
the identity, so a different spelling would address a different collection and
silently orphan the old one.

An override row only counts when it actually carries an identity field. A row
that merely switches a scope off must not move the scope to another collection.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

ScopeAxis = Literal["process", "ai", "user", "processor"]

#: Partition axis -> RAG scope name. The Owner's mapping: the corpus is one
#: process-wide setting, session history is per AI instance, repository code is
#: per user. A new scope is added here and nowhere else.
_AXIS_TO_SCOPE: dict[str, str] = {
    "process": "corpus",
    "ai": "session",
    "user": "repo",
}


@dataclass(frozen=True)
class EmbeddingScope:
    """Which partition of the world an embedding request belongs to.

    ``axis`` names the primary partition; the id fields carry the values the
    axis refers to. ``axis="process"`` means "one global identity" and needs no
    ids — that is the corpus default and the fallback for every unset scope.
    """

    axis: ScopeAxis = "process"
    user_id: UUID | str | None = None
    processor_id: UUID | str | None = None
    ai_instance_id: UUID | str | None = None

    def selector(self) -> dict[str, str]:
        """Metadata ``where`` filter for this scope.

        Only the ids that are set are returned; an empty dict means "no logical
        narrowing", which is the global/process case. Values are stringified
        because Chroma metadata is JSON-typed and UUIDs are stored as text.
        """
        selector: dict[str, str] = {}
        for key, value in (
            ("user_id", self.user_id),
            ("processor_id", self.processor_id),
            ("ai_instance_id", self.ai_instance_id),
        ):
            if value:
                selector[key] = str(value)
        return selector


@dataclass(frozen=True)
class EmbeddingIdentity:
    """The vector space a scope produces vectors in."""

    provider: str
    model: str
    dimension: str

    def fingerprint(self) -> str:
        """Short stable hash used as the collection-name suffix.

        The exact input format is a compatibility contract: the live corpus
        collection is ``kait_corpus_431bd6ce``, derived from
        ``sha256("aieev|qwen/qwen3-embedding-8b|4096")[:8]``. Changing the
        separator, the field order or the empty-value spelling would orphan
        those vectors behind a new name, so keep it byte-identical.
        """
        raw = f"{self.provider}|{self.model}|{self.dimension}"
        return hashlib.sha256(raw.encode()).hexdigest()[:8]

    def is_unset(self) -> bool:
        return not self.provider and not self.model


def _scope_name_for_axis(axis: str) -> str | None:
    """The RAG scope name a partition axis belongs to.

    The axis-to-scope mapping is the Owner's: ``process`` is the corpus, ``ai`` is
    the session history, ``user`` is the repository code. Keeping it in one place
    means a future scope only has to be added here, not at every call site.
    """
    return _AXIS_TO_SCOPE.get(axis)


def _identity_from_override(scope: EmbeddingScope) -> EmbeddingIdentity | None:
    """The identity a stored per-scope override resolves to, or ``None``.

    ``None`` is the common answer and means "inherit the process-wide identity".
    Import failures are swallowed on purpose: settings resolution must never be
    the reason a collection cannot be named.
    """
    scope_name = _scope_name_for_axis(scope.axis)
    if scope_name is None:
        return None
    try:
        from . import scope_settings

        partition = None
        if scope.axis == "ai":
            partition = scope_settings.ai_scope_key(scope.ai_instance_id)
        elif scope.axis == "user":
            partition = scope_settings.user_scope_key(scope.user_id)
        row = scope_settings.identity_override(scope_name, partition)
    except Exception:  # noqa: BLE001 - never break collection naming
        return None
    if row is None:
        return None
    return EmbeddingIdentity(
        provider=str(row.embedding_provider or "").strip().lower(),
        model=str(row.embedding_model or "").strip(),
        dimension=str(row.embedding_dimension) if row.embedding_dimension else "",
    )


def resolve_embedding_identity(scope: EmbeddingScope | None = None) -> EmbeddingIdentity:
    """Resolve the embedding identity for ``scope``.

    Reads the process-wide configuration, then lets a stored per-scope override
    win. A scope with no override row resolves to exactly the same identity as
    before this module consulted settings at all — that is what keeps the live
    corpus collection ``kait_corpus_431bd6ce`` and its 69,958 vectors addressable.

    Values are normalised exactly as the previous implementation did — provider
    and model lowercased/stripped, dimension stringified or empty — because the
    collection-name fingerprint depends on that spelling.
    """
    if scope is not None:
        override = _identity_from_override(scope)
        if override is not None:
            return override

    try:
        from kait_os_main.core.config import Config

        provider = str(getattr(Config, "EMBEDDING_PROVIDER", "") or "")
        model = str(getattr(Config, "EMBEDDING_MODEL", "") or "")
        raw_dim = getattr(Config, "EMBEDDING_DIMENSION", None)
        dimension = str(raw_dim) if raw_dim else ""
    except Exception:  # noqa: BLE001 - config import must not break resolution
        import os

        provider = os.getenv("EMBEDDING_PROVIDER", "")
        model = os.getenv("EMBEDDING_MODEL", "")
        dimension = os.getenv("EMBEDDING_DIMENSION", "")
    return EmbeddingIdentity(
        provider=provider.strip().lower(),
        model=model.strip(),
        dimension=dimension.strip(),
    )


def scoped_collection_name(base: str, scope: EmbeddingScope | None = None) -> str:
    """``base`` plus the identity fingerprint, or ``base`` alone when unset.

    Unset identity keeps the bare base name so an environment with no embedding
    configuration still addresses a usable collection instead of a ``_`` suffix
    nobody can reproduce.
    """
    identity = resolve_embedding_identity(scope)
    if identity.is_unset():
        return base
    return f"{base}_{identity.fingerprint()}"
