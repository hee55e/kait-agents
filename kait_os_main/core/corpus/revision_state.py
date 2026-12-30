from __future__ import annotations

import logging

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.corpus import CorpusRevisionState

logger = logging.getLogger(__name__)


CorpusRevisionKind = Literal["content", "embedding", "search"]

_INITIAL_REVISIONS = {
    "content": "content:v1:0:init",
    "embedding": "embedding:v1:0:init",
    "search": "search:v1:0:init",
}
_COUNTER_FIELD = {
    "content": "content_event_count",
    "embedding": "embedding_event_count",
    "search": "search_event_count",
}
_REVISION_FIELD = {
    "content": "content_revision",
    "embedding": "embedding_index_revision",
    "search": "search_projection_revision",
}
_LAST_EVENT_FIELD = {
    "content": "last_content_event_id",
    "embedding": "last_embedding_event_id",
    "search": "last_search_event_id",
}
_TOKEN_PREFIX = {
    "content": "content",
    "embedding": "embedding",
    "search": "search",
}


@dataclass(frozen=True, slots=True)
class CorpusRevisionSnapshot:
    user_id: UUID | str | None
    processor_id: UUID | str | None
    content_revision: str
    embedding_index_revision: str
    search_projection_revision: str
    content_event_count: int
    embedding_event_count: int
    search_event_count: int
    updated_at: datetime | None = None


def build_corpus_revision_token(kind: CorpusRevisionKind, counter: int, *, nonce: str | None = None) -> str:
    """Build an opaque monotonic-ish revision token for one corpus read model lane."""

    safe_counter = max(0, int(counter or 0))
    suffix = str(nonce or uuid4().hex[:12]).strip() or uuid4().hex[:12]
    return f"{_TOKEN_PREFIX[kind]}:v1:{safe_counter}:{suffix}"


def corpus_revision_snapshot_from_state(state: CorpusRevisionState) -> CorpusRevisionSnapshot:
    return CorpusRevisionSnapshot(
        user_id=getattr(state, "user_id", None),
        processor_id=getattr(state, "processor_id", None),
        content_revision=str(getattr(state, "content_revision", None) or _INITIAL_REVISIONS["content"]),
        embedding_index_revision=str(
            getattr(state, "embedding_index_revision", None) or _INITIAL_REVISIONS["embedding"]
        ),
        search_projection_revision=str(
            getattr(state, "search_projection_revision", None) or _INITIAL_REVISIONS["search"]
        ),
        content_event_count=int(getattr(state, "content_event_count", 0) or 0),
        embedding_event_count=int(getattr(state, "embedding_event_count", 0) or 0),
        search_event_count=int(getattr(state, "search_event_count", 0) or 0),
        updated_at=getattr(state, "updated_at", None),
    )


async def get_corpus_revision_state(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
) -> CorpusRevisionState | None:
    result = await db.execute(
        select(CorpusRevisionState).where(
            CorpusRevisionState.user_id == user_id,
            CorpusRevisionState.processor_id == processor_id,
        )
    )
    return result.scalar_one_or_none()


async def get_corpus_revision_snapshot(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
) -> CorpusRevisionSnapshot | None:
    state = await get_corpus_revision_state(db, user_id=user_id, processor_id=processor_id)
    if state is None:
        return None
    return corpus_revision_snapshot_from_state(state)


async def ensure_corpus_revision_state(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
) -> CorpusRevisionState:
    state = await get_corpus_revision_state(db, user_id=user_id, processor_id=processor_id)
    if state is not None:
        return state
    state = CorpusRevisionState(user_id=user_id, processor_id=processor_id)
    db.add(state)
    await db.flush()
    return state


async def bump_corpus_revision_state(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    kind: CorpusRevisionKind,
    event_id: UUID | str | None = None,
) -> CorpusRevisionSnapshot:
    """Advance one corpus freshness lane in the source-owned read model.

    The caller owns transaction commit. This helper deliberately updates only the
    compact cursor row, not corpus content truth.
    """

    state = await ensure_corpus_revision_state(db, user_id=user_id, processor_id=processor_id)
    counter_field = _COUNTER_FIELD[kind]
    revision_field = _REVISION_FIELD[kind]
    last_event_field = _LAST_EVENT_FIELD[kind]
    next_counter = int(getattr(state, counter_field, 0) or 0) + 1
    setattr(state, counter_field, next_counter)
    setattr(state, revision_field, build_corpus_revision_token(kind, next_counter))
    if event_id is not None:
        setattr(state, last_event_field, event_id)
    state.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return corpus_revision_snapshot_from_state(state)


async def bump_corpus_content_revision(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    event_id: UUID | str | None = None,
) -> CorpusRevisionSnapshot:
    return await bump_corpus_revision_state(
        db,
        user_id=user_id,
        processor_id=processor_id,
        kind="content",
        event_id=event_id,
    )


async def bump_corpus_embedding_index_revision(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    event_id: UUID | str | None = None,
) -> CorpusRevisionSnapshot:
    return await bump_corpus_revision_state(
        db,
        user_id=user_id,
        processor_id=processor_id,
        kind="embedding",
        event_id=event_id,
    )


async def bump_corpus_search_projection_revision(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    event_id: UUID | str | None = None,
) -> CorpusRevisionSnapshot:
    return await bump_corpus_revision_state(
        db,
        user_id=user_id,
        processor_id=processor_id,
        kind="search",
        event_id=event_id,
    )


async def try_bump_corpus_revision_state(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    kind: CorpusRevisionKind,
    event_id: UUID | str | None = None,
    context: str = "corpus_revision_state",
) -> CorpusRevisionSnapshot | None:
    try:
        return await bump_corpus_revision_state(
            db,
            user_id=user_id,
            processor_id=processor_id,
            kind=kind,
            event_id=event_id,
        )
    except Exception as exc:
        logger.warning("Failed to bump %s revision state for %s: %s", kind, context, exc)
        return None


async def try_bump_corpus_content_revision(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    event_id: UUID | str | None = None,
    context: str = "corpus_content_revision",
) -> CorpusRevisionSnapshot | None:
    return await try_bump_corpus_revision_state(
        db,
        user_id=user_id,
        processor_id=processor_id,
        kind="content",
        event_id=event_id,
        context=context,
    )


async def try_bump_corpus_embedding_index_revision(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    event_id: UUID | str | None = None,
    context: str = "corpus_embedding_index_revision",
) -> CorpusRevisionSnapshot | None:
    return await try_bump_corpus_revision_state(
        db,
        user_id=user_id,
        processor_id=processor_id,
        kind="embedding",
        event_id=event_id,
        context=context,
    )


async def try_bump_corpus_search_projection_revision(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    processor_id: UUID | str,
    event_id: UUID | str | None = None,
    context: str = "corpus_search_projection_revision",
) -> CorpusRevisionSnapshot | None:
    return await try_bump_corpus_revision_state(
        db,
        user_id=user_id,
        processor_id=processor_id,
        kind="search",
        event_id=event_id,
        context=context,
    )


__all__ = [
    "CorpusRevisionKind",
    "CorpusRevisionSnapshot",
    "build_corpus_revision_token",
    "corpus_revision_snapshot_from_state",
    "get_corpus_revision_state",
    "get_corpus_revision_snapshot",
    "ensure_corpus_revision_state",
    "bump_corpus_revision_state",
    "bump_corpus_content_revision",
    "bump_corpus_embedding_index_revision",
    "bump_corpus_search_projection_revision",
    "try_bump_corpus_revision_state",
    "try_bump_corpus_content_revision",
    "try_bump_corpus_embedding_index_revision",
    "try_bump_corpus_search_projection_revision",
]
