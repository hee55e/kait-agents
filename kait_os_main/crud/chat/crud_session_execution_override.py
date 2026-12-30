from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.sessions.personal.execution_override import (
    SessionExecutionOverrideDocumentError,
    build_empty_session_execution_override_document,
    normalize_session_execution_override_document,
)
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.chat_session_execution_override import (
    ChatSessionExecutionOverride,
)


@dataclass(frozen=True)
class SessionExecutionOverrideMutationResult:
    status: str
    document: dict[str, Any]
    current_revision: int


def _document_from_row(row: ChatSessionExecutionOverride | None) -> dict[str, Any]:
    if row is None:
        return build_empty_session_execution_override_document()
    return normalize_session_execution_override_document(
        {
            "schema": "kait.session-execution-override.v1",
            "schema_version": int(row.schema_version),
            "revision": int(row.revision),
            "model_id": row.model_id,
            "effort": row.effort,
            "approval_mode": row.approval_mode,
            "digest": row.digest,
            "updated_at": str(row.updated_at) if row.updated_at else None,
            "updated_by_user_id": str(row.updated_by_user_id) if row.updated_by_user_id else None,
        },
        require_digest=True,
    )


async def get_session_execution_override_document(
    db: AsyncSession,
    *,
    session_id: UUID,
) -> dict[str, Any]:
    result = await db.execute(
        select(ChatSessionExecutionOverride).where(
            ChatSessionExecutionOverride.session_id == session_id
        )
    )
    return _document_from_row(result.scalar_one_or_none())


async def load_owned_session_execution_override_document(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
) -> dict[str, Any]:
    """Load an owned override; an unmaterialized seed inherits processor defaults."""

    result = await db.execute(select(ChatSession).where(ChatSession.session_id == session_id))
    parent = result.scalar_one_or_none()
    if parent is None:
        return build_empty_session_execution_override_document()
    if parent.user_id != user_id:
        raise RuntimeError("session_execution_override_owner_binding_mismatch")
    return await get_session_execution_override_document(db, session_id=session_id)


async def update_session_execution_override_document(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    expected_revision: int,
    document: dict[str, Any],
) -> SessionExecutionOverrideMutationResult:
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.session_id == session_id)
        .with_for_update()
    )
    parent = result.scalar_one_or_none()
    if parent is None or parent.user_id != user_id:
        return SessionExecutionOverrideMutationResult(
            status="not_found",
            document={},
            current_revision=0,
        )

    result = await db.execute(
        select(ChatSessionExecutionOverride)
        .where(ChatSessionExecutionOverride.session_id == session_id)
        .with_for_update()
    )
    row = result.scalar_one_or_none()
    current = _document_from_row(row)
    current_revision = int(current["revision"])
    if current_revision != int(expected_revision):
        return SessionExecutionOverrideMutationResult(
            status="revision_conflict",
            document=current,
            current_revision=current_revision,
        )

    normalized = normalize_session_execution_override_document(document, require_digest=True)
    if int(normalized["revision"]) != current_revision + 1:
        raise ValueError("next_revision_mismatch")

    if row is None:
        row = ChatSessionExecutionOverride(
            session_id=session_id,
            schema_version=normalized["schema_version"],
            revision=normalized["revision"],
            model_id=normalized["model_id"],
            effort=normalized["effort"],
            approval_mode=normalized["approval_mode"],
            digest=normalized["digest"],
            updated_at=normalized["updated_at"],
            updated_by_user_id=user_id,
        )
        db.add(row)
    else:
        row.schema_version = normalized["schema_version"]
        row.revision = normalized["revision"]
        row.model_id = normalized["model_id"]
        row.effort = normalized["effort"]
        row.approval_mode = normalized["approval_mode"]
        row.digest = normalized["digest"]
        row.updated_at = normalized["updated_at"]
        row.updated_by_user_id = user_id

    await db.flush()
    await db.refresh(row)
    persisted = _document_from_row(row)
    return SessionExecutionOverrideMutationResult(
        status="updated",
        document=persisted,
        current_revision=int(persisted["revision"]),
    )


__all__ = [
    "SessionExecutionOverrideDocumentError",
    "SessionExecutionOverrideMutationResult",
    "get_session_execution_override_document",
    "load_owned_session_execution_override_document",
    "update_session_execution_override_document",
]
