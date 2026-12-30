from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.permissions.session_authorization_policy_document import (
    build_empty_session_authorization_document,
    normalize_session_authorization_document,
)
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.chat_session_tool_authorization import (
    ChatSessionToolAuthorizationOverride,
)
from kait_os_main.utils.json_utils import clone_json_value


@dataclass(frozen=True)
class SessionToolAuthorizationMutationResult:
    status: str
    document: dict[str, Any]
    current_revision: int


def _document_from_row(row: ChatSessionToolAuthorizationOverride | None) -> dict[str, Any]:
    if row is None:
        return build_empty_session_authorization_document()
    return normalize_session_authorization_document(
        {
            "schema": "kait.session-tool-authorization.v1",
            "schema_version": int(row.schema_version),
            "revision": int(row.revision),
            "rules": clone_json_value(row.rules or []),
            "digest": row.digest,
            "updated_at": str(row.updated_at) if row.updated_at else None,
            "updated_by_user_id": str(row.updated_by_user_id) if row.updated_by_user_id else None,
        },
        require_digest=True,
    )


async def get_owned_session(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    for_update: bool = False,
) -> ChatSession | None:
    statement = select(ChatSession).where(
        ChatSession.session_id == session_id,
        ChatSession.user_id == user_id,
    )
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def get_session_tool_authorization_document(
    db: AsyncSession,
    *,
    session_id: UUID,
) -> dict[str, Any]:
    result = await db.execute(
        select(ChatSessionToolAuthorizationOverride).where(
            ChatSessionToolAuthorizationOverride.session_id == session_id
        )
    )
    return _document_from_row(result.scalar_one_or_none())


async def load_owned_session_tool_authorization_document(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
) -> dict[str, Any]:
    """Load an owned overlay; an unmaterialized seed inherits account policy."""

    result = await db.execute(
        select(ChatSession).where(ChatSession.session_id == session_id)
    )
    parent = result.scalar_one_or_none()
    if parent is None:
        return build_empty_session_authorization_document()
    if parent.user_id != user_id:
        raise RuntimeError("session_tool_authorization_owner_binding_mismatch")
    return await get_session_tool_authorization_document(
        db,
        session_id=session_id,
    )


async def update_session_tool_authorization_document(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    expected_revision: int,
    document: dict[str, Any],
) -> SessionToolAuthorizationMutationResult:
    parent = await get_owned_session(
        db,
        session_id=session_id,
        user_id=user_id,
        for_update=True,
    )
    if parent is None:
        return SessionToolAuthorizationMutationResult(
            status="not_found",
            document={},
            current_revision=0,
        )

    result = await db.execute(
        select(ChatSessionToolAuthorizationOverride)
        .where(ChatSessionToolAuthorizationOverride.session_id == session_id)
        .with_for_update()
    )
    row = result.scalar_one_or_none()
    current = _document_from_row(row)
    current_revision = int(current["revision"])
    if current_revision != int(expected_revision):
        return SessionToolAuthorizationMutationResult(
            status="revision_conflict",
            document=current,
            current_revision=current_revision,
        )

    normalized = normalize_session_authorization_document(document, require_digest=True)
    if int(normalized["revision"]) != current_revision + 1:
        raise ValueError("next_revision_mismatch")

    if row is None:
        row = ChatSessionToolAuthorizationOverride(
            session_id=session_id,
            schema_version=normalized["schema_version"],
            revision=normalized["revision"],
            rules=clone_json_value(normalized["rules"]),
            digest=normalized["digest"],
            updated_at=normalized["updated_at"],
            updated_by_user_id=user_id,
        )
        db.add(row)
    else:
        row.schema_version = normalized["schema_version"]
        row.revision = normalized["revision"]
        row.rules = clone_json_value(normalized["rules"])
        row.digest = normalized["digest"]
        row.updated_at = normalized["updated_at"]
        row.updated_by_user_id = user_id

    await db.flush()
    await db.refresh(row)
    persisted = _document_from_row(row)
    return SessionToolAuthorizationMutationResult(
        status="updated",
        document=persisted,
        current_revision=int(persisted["revision"]),
    )


async def clear_session_tool_authorization_if_present(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    updated_at: str,
) -> dict[str, Any] | None:
    parent = await get_owned_session(
        db,
        session_id=session_id,
        user_id=user_id,
        for_update=True,
    )
    if parent is None:
        return None
    result = await db.execute(
        select(ChatSessionToolAuthorizationOverride)
        .where(ChatSessionToolAuthorizationOverride.session_id == session_id)
        .with_for_update()
    )
    row = result.scalar_one_or_none()
    if row is None:
        return None
    current = _document_from_row(row)
    next_document = normalize_session_authorization_document(
        {
            "schema": "kait.session-tool-authorization.v1",
            "schema_version": 1,
            "revision": int(current["revision"]) + 1,
            "rules": [],
            "updated_at": updated_at,
            "updated_by_user_id": str(user_id),
        },
        require_digest=False,
    )
    row.schema_version = 1
    row.revision = next_document["revision"]
    row.rules = []
    row.digest = next_document["digest"]
    row.updated_at = next_document["updated_at"]
    row.updated_by_user_id = user_id
    await db.flush()
    await db.refresh(row)
    return _document_from_row(row)
