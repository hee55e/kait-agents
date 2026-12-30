"""
Message Repository - persistence/query owner only.
Semantic history shaping lives in `session_history_read_model`.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.db_models.models import ChatMessage

from .message_repository_parts.core.media import MessageRepositoryHelperMediaMixin
from .message_repository_parts.core.segments import MessageRepositoryHelperSegmentMixin
from .message_repository_parts.execution.write_core import MessageRepositoryWriteCoreMixin
from .message_repository_parts.flows.turn import MessageRepositoryWriteTurnMixin

logger = logging.getLogger(__name__)


def _session_history_read_model():
    from kait_os_main.core.common import session_history_read_model

    return session_history_read_model


class MessageRepository(
    MessageRepositoryWriteCoreMixin,
    MessageRepositoryWriteTurnMixin,
    MessageRepositoryHelperMediaMixin,
    MessageRepositoryHelperSegmentMixin,
):
    """Persistence/query owner for chat messages."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_session_messages(
        self,
        *,
        session_id: UUID,
        limit: int | None = 50,
        min_message_order: int | None = None,
        exclude_message_id: UUID | str | None = None,
    ) -> list[ChatMessage]:
        where_conditions = [ChatMessage.session_id == session_id]
        if isinstance(min_message_order, int) and min_message_order >= 0:
            where_conditions.append(ChatMessage.message_order >= min_message_order)
        normalized_exclude_message_id = coerce_uuid(exclude_message_id)
        if normalized_exclude_message_id is not None:
            where_conditions.append(ChatMessage.message_id != normalized_exclude_message_id)

        if limit:
            stmt = (
                select(ChatMessage)
                .where(*where_conditions)
                .order_by(ChatMessage.message_order.desc())
                .limit(limit)
            )
        else:
            stmt = (
                select(ChatMessage)
                .where(*where_conditions)
                .order_by(ChatMessage.message_order)
            )

        result = await self.db.execute(stmt)
        messages = result.scalars().all()
        return list(reversed(messages)) if limit else messages

    async def list_session_actor_projection_rows(
        self,
        *,
        session_id: UUID,
        scan_limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Return newest durable actor fields plus one bounded overflow probe.

        This is a persistence/query helper only. Actor meaning, filtering, dedupe,
        and truncation semantics belong to `session_observed_actor_read_model`.
        """
        normalized_scan_limit = max(1, int(scan_limit or 1))
        stmt = (
            select(
                ChatMessage.message_order,
                ChatMessage.timestamp,
                ChatMessage.sender_type,
                ChatMessage.message_metadata,
            )
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.message_order.desc())
            .limit(normalized_scan_limit + 1)
        )
        result = await self.db.execute(stmt)
        rows: list[dict[str, Any]] = []
        for row in result.mappings():
            metadata = row.get("message_metadata")
            rows.append(
                {
                    "message_order": row.get("message_order"),
                    "timestamp": row.get("timestamp"),
                    "sender_type": row.get("sender_type"),
                    "message_metadata": metadata if isinstance(metadata, dict) else {},
                }
            )
        return rows

    async def list_session_messages_before(
        self,
        *,
        session_id: UUID,
        before_message_order: int,
        limit: int = 50,
        min_message_order: int | None = None,
    ) -> list[ChatMessage]:
        """Return a bounded ascending page of durable rows older than the cursor."""
        if before_message_order <= 0:
            return []
        normalized_limit = max(1, int(limit or 1))
        where_conditions = [
            ChatMessage.session_id == session_id,
            ChatMessage.message_order < before_message_order,
        ]
        if isinstance(min_message_order, int) and min_message_order >= 0:
            where_conditions.append(ChatMessage.message_order >= min_message_order)

        stmt = (
            select(ChatMessage)
            .where(*where_conditions)
            .order_by(ChatMessage.message_order.desc())
            .limit(normalized_limit)
        )
        result = await self.db.execute(stmt)
        messages = list(result.scalars().all())
        return list(reversed(messages))

    async def list_session_compaction_authority_rows_before(
        self,
        *,
        session_id: UUID,
        before_message_order: int,
        min_message_order: int,
        limit: int = 256,
    ) -> list[dict[str, Any]]:
        """Bounded metadata-only user-ingress page; authority stays in the read model."""
        stmt = (
            select(ChatMessage.message_id, ChatMessage.session_id, ChatMessage.message_order,
                   ChatMessage.sender_type, ChatMessage.message_metadata)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.sender_type == "user",
                ChatMessage.message_order >= min_message_order,
                ChatMessage.message_order < before_message_order,
            )
            .order_by(ChatMessage.message_order.desc())
            .limit(max(1, min(int(limit), 256)))
        )
        result = await self.db.execute(stmt)
        return [dict(row) for row in result.mappings()]

    async def session_has_message_before(
        self,
        *,
        session_id: UUID,
        before_message_order: int,
        min_message_order: int | None = None,
    ) -> bool:
        if before_message_order <= 0:
            return False
        where_conditions = [
            ChatMessage.session_id == session_id,
            ChatMessage.message_order < before_message_order,
        ]
        if isinstance(min_message_order, int) and min_message_order >= 0:
            where_conditions.append(ChatMessage.message_order >= min_message_order)

        stmt = select(ChatMessage.message_id).where(*where_conditions).limit(1)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def list_session_compaction_summary_candidate_messages(
        self,
        *,
        session_id: UUID,
        limit: int = 8,
        min_message_order: int | None = None,
    ) -> list[ChatMessage]:
        """Return newest durable rows that may be completed compaction summaries.

        This is a persistence/query helper only.  The read-model validates whether
        a returned candidate is a completed summary boundary before using it for
        model-context projection.
        """
        normalized_limit = max(1, min(int(limit or 1), 32))
        snapshot_expr = ChatMessage.message_metadata["session_compaction_snapshot_id"].as_string()
        where_conditions = [
            ChatMessage.session_id == session_id,
            snapshot_expr.is_not(None),
        ]
        if isinstance(min_message_order, int) and min_message_order >= 0:
            where_conditions.append(ChatMessage.message_order >= min_message_order)

        stmt = (
            select(ChatMessage)
            .where(*where_conditions)
            .order_by(ChatMessage.message_order.desc())
            .limit(normalized_limit)
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def _get_immediately_previous_session_row(
        self,
        *,
        session_id: UUID,
        before_message_order: int,
        min_message_order: int | None = None,
    ) -> ChatMessage | None:
        where_conditions = [
            ChatMessage.session_id == session_id,
            ChatMessage.message_order < before_message_order,
        ]
        if isinstance(min_message_order, int) and min_message_order >= 0:
            where_conditions.append(ChatMessage.message_order >= min_message_order)

        stmt = (
            select(ChatMessage)
            .where(*where_conditions)
            .order_by(ChatMessage.message_order.desc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        messages = result.scalars().all()
        return messages[0] if messages else None

    async def list_session_display_count_rows(
        self,
        *,
        session_ids: list[UUID],
        user_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        if not session_ids:
            return []

        stmt = (
            select(
                ChatMessage.session_id,
                ChatMessage.message_order,
                ChatMessage.sender_type,
                ChatMessage.content,
                ChatMessage.message_metadata,
                ChatMessage.tool_calls,
            )
            .where(ChatMessage.session_id.in_(session_ids))
            .order_by(ChatMessage.session_id.asc(), ChatMessage.message_order.asc())
        )
        if user_id is not None:
            stmt = stmt.where(ChatMessage.user_id == user_id)

        result = await self.db.execute(stmt)
        rows: list[dict[str, Any]] = []
        for row in result.mappings():
            message_metadata = row.get("message_metadata")
            rows.append(
                {
                    "session_id": row.get("session_id"),
                    "message_order": row.get("message_order"),
                    "sender_type": row.get("sender_type"),
                    "content": row.get("content"),
                    "message_metadata": message_metadata if isinstance(message_metadata, dict) else {},
                    "tool_calls": row.get("tool_calls"),
                }
            )
        return rows

    @classmethod
    def _rows_belong_to_same_turn(cls, older_row: Any, newer_row: Any) -> bool:
        return _session_history_read_model().rows_belong_to_same_turn(older_row, newer_row)

    @classmethod
    def _apply_turn_aware_history_limit(cls, history_rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        return _session_history_read_model().apply_turn_aware_history_limit(history_rows, limit)

    @classmethod
    def apply_turn_aware_history_limit(cls, history_rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        return cls._apply_turn_aware_history_limit(history_rows, limit)

    @classmethod
    def _is_empty_non_marker_assistant_row(cls, row: dict[str, Any]) -> bool:
        return _session_history_read_model().is_empty_non_marker_assistant_row(row)

    @classmethod
    def _drop_empty_non_marker_assistant_rows(cls, history_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return _session_history_read_model().drop_empty_non_marker_assistant_rows(history_rows)

    @classmethod
    def count_display_messages_from_history_rows(cls, history_rows: list[dict[str, Any]]) -> int:
        return _session_history_read_model().count_display_messages_from_history_rows(history_rows)

    @staticmethod
    def _build_display_count_history_row(row: Mapping[str, Any]) -> dict[str, Any]:
        return _session_history_read_model().build_display_count_history_row(row)

    def _build_history_row(self, msg: ChatMessage) -> dict[str, Any]:
        return _session_history_read_model().build_history_row(self, msg)

    async def _expand_messages_to_turn_boundary(
        self,
        *,
        session_id: UUID,
        messages: list[ChatMessage],
        min_message_order: int | None = None,
    ) -> list[ChatMessage]:
        return await _session_history_read_model().expand_messages_to_turn_boundary(
            self,
            session_id=session_id,
            messages=messages,
            min_message_order=min_message_order,
        )

    async def _augment_history_rows_with_journal_recovery(
        self,
        *,
        session_id: UUID,
        history_rows: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return await _session_history_read_model().augment_history_rows_with_journal_recovery(
            self,
            session_id=session_id,
            history_rows=history_rows,
        )

    async def get_session_history(
        self,
        session_id: UUID,
        limit: int | None = 50,
        include_multimodal: bool = True,
        min_message_order: int | None = None,
    ) -> list[dict[str, Any]]:
        """Compatibility facade; session-history read semantics are owned by read-model."""
        try:
            return await _session_history_read_model().load_session_history(
                self,
                session_id=session_id,
                limit=limit,
                include_multimodal=include_multimodal,
                min_message_order=min_message_order,
            )
        except Exception as e:
            logger.error("Failed to get session history for session %s: %s", session_id, e)
            raise

    async def get_session_history_page_before(
        self,
        session_id: UUID,
        *,
        before_message_order: int,
        limit: int = 50,
        include_multimodal: bool = True,
        min_message_order: int | None = None,
    ) -> dict[str, Any]:
        """Compatibility facade for bounded older-history pagination."""
        try:
            return await _session_history_read_model().load_session_history_page_before(
                self,
                session_id=session_id,
                before_message_order=before_message_order,
                limit=limit,
                include_multimodal=include_multimodal,
                min_message_order=min_message_order,
            )
        except Exception as e:
            logger.error("Failed to get older session history page for session %s: %s", session_id, e)
            raise

    async def get_session_model_context_history_window(
        self,
        session_id: UUID,
        *,
        include_multimodal: bool = True,
        min_message_order: int | None = None,
        exclude_message_id: UUID | str | None = None,
        allow_full_history_fallback: bool = True,
        fallback_message_limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Load a compaction-projection-equivalent durable window for model context."""
        try:
            return await _session_history_read_model().load_model_context_history_window(
                self,
                session_id=session_id,
                include_multimodal=include_multimodal,
                min_message_order=min_message_order,
                exclude_message_id=exclude_message_id,
                allow_full_history_fallback=allow_full_history_fallback,
                fallback_message_limit=fallback_message_limit,
            )
        except Exception as e:
            logger.error("Failed to get model-context history window for session %s: %s", session_id, e)
            raise

    async def get_session_display_message_counts(
        self,
        *,
        session_ids: list[UUID],
        user_id: UUID | None = None,
    ) -> dict[UUID, int]:
        """Compatibility facade; display-count semantics are owned by read-model."""
        return await _session_history_read_model().get_session_display_message_counts(
            self,
            session_ids=session_ids,
            user_id=user_id,
        )

    async def get_session_token_ledger(
        self,
        session_id: UUID,
        *,
        user_id: UUID,
        limit: int = 200,
    ) -> dict[str, Any]:
        """세션 토큰 원장 조회 (누적 요약 + 엔트리)."""
        from .token_ledger_repository import TokenLedgerRepository

        token_repo = TokenLedgerRepository(self.db)
        entries = await token_repo.list_session_entries(
            session_id=session_id,
            user_id=user_id,
            limit=limit,
        )
        summary = await token_repo.get_session_summary(
            session_id=session_id,
            user_id=user_id,
            limit=limit,
        )
        return {
            "session_id": str(session_id),
            "summary": summary,
            "entries": entries,
        }
