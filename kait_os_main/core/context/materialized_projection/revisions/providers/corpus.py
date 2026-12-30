from __future__ import annotations

from hashlib import sha256
from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import RevisionDependency
from kait_os_main.core.context.materialized_projection.keying import stable_projection_digest
from kait_os_main.core.context.materialized_projection.revisions.base import (
    RevisionProviderContext,
    RevisionProviderResult,
)
from kait_os_main.core.corpus.revision_state import get_corpus_revision_snapshot


def _hash_text(value: Any) -> str:
    return sha256(str(value or "").encode("utf-8")).hexdigest()


def compute_corpus_rows_revision(*, imprints: list[Any], edges: list[Any] | None = None) -> str:
    """Compute a deterministic content revision from corpus row-like objects.

    This is a correctness-first fallback for materialized projection freshness.
    It is not the final O(1) materialized revision ledger; future production
    rollout should replace request-path row scans with a source-owned revision
    ledger/read model.
    """

    imprint_payload: list[dict[str, Any]] = []
    for imprint in imprints:
        imprint_payload.append(
            {
                "imprint_id": str(getattr(imprint, "imprint_id", "") or ""),
                "processor_id": str(getattr(imprint, "processor_id", "") or ""),
                "name": getattr(imprint, "name", None),
                "imprint_type": getattr(imprint, "imprint_type", None),
                "node_type": getattr(imprint, "node_type", None),
                "context_projection": getattr(imprint, "context_projection", None),
                "is_on": bool(getattr(imprint, "is_on", False)),
                "embed_enabled": bool(getattr(imprint, "embed_enabled", False)),
                "embedding_status": getattr(imprint, "embedding_status", None),
                "vector_id": getattr(imprint, "vector_id", None),
                "content_hash": _hash_text(getattr(imprint, "content", None)),
                "metadata_hash": stable_projection_digest(getattr(imprint, "imprint_metadata", None) or {}),
            }
        )
    edge_payload: list[dict[str, Any]] = []
    for edge in edges or []:
        edge_payload.append(
            {
                "edge_id": str(getattr(edge, "edge_id", "") or ""),
                "processor_id": str(getattr(edge, "processor_id", "") or ""),
                "source_id": str(getattr(edge, "source_id", "") or ""),
                "target_id": str(getattr(edge, "target_id", "") or ""),
                "relation_type": getattr(edge, "relation_type", None),
                "weight": getattr(edge, "weight", None),
                "is_directed": bool(getattr(edge, "is_directed", False)),
            }
        )
    return stable_projection_digest(
        {
            "imprints": sorted(imprint_payload, key=lambda item: item["imprint_id"]),
            "edges": sorted(edge_payload, key=lambda item: item["edge_id"]),
        }
    )


class CorpusContentRevisionProvider:
    """O(1) corpus content revision provider backed by corpus-owned state."""

    name = "corpus_content_revision"

    async def resolve(self, context: RevisionProviderContext) -> RevisionProviderResult:
        db = context.db_session
        processor_id = getattr(context.processor, "processor_id", None)
        user_id = context.user_id
        if db is None or not hasattr(db, "execute") or not processor_id or not user_id:
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="unavailable", source="corpus_revision_state", status="unknown")
            )
        snapshot = await get_corpus_revision_snapshot(db, user_id=user_id, processor_id=processor_id)
        if snapshot is None:
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="missing", source="corpus_revision_state", status="unknown")
            )
        return RevisionProviderResult(
            RevisionDependency(
                name=self.name,
                value=snapshot.content_revision,
                source="corpus_revision_state",
                status="fresh",
            )
        )


class CorpusEmbeddingIndexRevisionProvider:
    """O(1) corpus embedding-index revision provider backed by corpus-owned state."""

    name = "corpus_embedding_index_revision"

    async def resolve(self, context: RevisionProviderContext) -> RevisionProviderResult:
        db = context.db_session
        processor_id = getattr(context.processor, "processor_id", None)
        user_id = context.user_id
        if db is None or not hasattr(db, "execute") or not processor_id or not user_id:
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="unavailable", source="corpus_revision_state", status="unknown")
            )
        snapshot = await get_corpus_revision_snapshot(db, user_id=user_id, processor_id=processor_id)
        if snapshot is None:
            return RevisionProviderResult(
                RevisionDependency(name=self.name, value="missing", source="corpus_revision_state", status="unknown")
            )
        return RevisionProviderResult(
            RevisionDependency(
                name=self.name,
                value=snapshot.embedding_index_revision,
                source="corpus_revision_state",
                status="fresh",
            )
        )


__all__ = [
    "CorpusContentRevisionProvider",
    "CorpusEmbeddingIndexRevisionProvider",
    "compute_corpus_rows_revision",
]
