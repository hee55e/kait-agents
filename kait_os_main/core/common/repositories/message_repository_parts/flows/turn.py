import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.db_models.models import ChatMessage

logger = logging.getLogger(__name__)


class MessageRepositoryWriteTurnMixin:
    """Legacy turn entrypoint kept as a journal-projection verifier only."""

    @staticmethod
    def _normalize_turn_trace_value(value: Any) -> str | None:
        if value in (None, ""):
            return None
        normalized = str(value).strip()
        return normalized or None

    @classmethod
    def _build_turn_trace_selector(
        cls,
        *,
        user_metadata: dict[str, Any] | None,
        ai_metadata: dict[str, Any] | None,
    ) -> dict[str, str]:
        selector: dict[str, str] = {}
        for key in ("execution_id", "turn_id", "trace_key"):
            normalized = cls._normalize_turn_trace_value(
                (ai_metadata or {}).get(key) if isinstance(ai_metadata, dict) else None
            ) or cls._normalize_turn_trace_value(
                (user_metadata or {}).get(key) if isinstance(user_metadata, dict) else None
            )
            if normalized:
                selector[key] = normalized
        return selector

    @classmethod
    def _row_matches_turn_selector(cls, row: ChatMessage, selector: dict[str, str]) -> bool:
        if not selector:
            return False
        metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
        for key, expected in selector.items():
            if cls._normalize_turn_trace_value(metadata.get(key)) != expected:
                return False
        return True

    @classmethod
    def _build_turn_selector_where_conditions(cls, selector: dict[str, str]) -> list[Any]:
        conditions: list[Any] = []
        for key, expected in selector.items():
            normalized_expected = cls._normalize_turn_trace_value(expected)
            if not normalized_expected:
                continue
            conditions.append(ChatMessage.message_metadata[key].as_string() == normalized_expected)
        return conditions

    async def _list_projected_turn_rows(
        self,
        *,
        session_id: UUID,
        selector: dict[str, str],
    ) -> list[ChatMessage]:
        if not selector:
            return []
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                *self._build_turn_selector_where_conditions(selector),
            )
            .order_by(ChatMessage.message_order)
        )
        result = await self.db.execute(stmt)
        return [
            row
            for row in result.scalars().all()
            if self._row_matches_turn_selector(row, selector)
        ]




    async def resolve_latest_assistant_message_id_after_trace_user_boundary(
        self,
        *,
        session_id: UUID,
        execution_id: Any,
        turn_id: Any,
    ) -> tuple[UUID | None, bool]:
        """Resolve the current same-trace block without rewriting an older block.

        One execution/turn can contain an internal user boundary such as a worker-fact
        continuation.  Compaction persistence must bind to the first assistant after
        the latest such boundary, or append a new block when no assistant has reached
        storage yet.  Falling back to the execution's first assistant would try to
        splice the new block through the intervening user row.
        """
        normalized_execution_id = self._normalize_turn_trace_value(execution_id)
        normalized_turn_id = self._normalize_turn_trace_value(turn_id)
        if not normalized_execution_id or not normalized_turn_id:
            return None, False

        projected_rows = await self._list_projected_turn_rows(
            session_id=session_id,
            selector={
                "execution_id": normalized_execution_id,
                "turn_id": normalized_turn_id,
            },
        )
        latest_user_index: int | None = None
        for index, row in enumerate(projected_rows):
            if str(getattr(row, "sender_type", "") or "").strip().lower() == "user":
                latest_user_index = index
        if latest_user_index is None:
            return None, False

        for row in projected_rows[latest_user_index + 1 :]:
            if str(getattr(row, "sender_type", "") or "").strip().lower() not in {
                "assistant",
                "ai",
            }:
                continue
            message_id = getattr(row, "message_id", None)
            if isinstance(message_id, UUID):
                return message_id, True
        return None, True


    async def resolve_first_assistant_message_id_by_trace(
        self,
        *,
        session_id: UUID,
        execution_id: Any,
        turn_id: Any,
    ) -> UUID | None:
        """Return the durable first assistant row for one execution/turn trace."""
        normalized_execution_id = self._normalize_turn_trace_value(execution_id)
        normalized_turn_id = self._normalize_turn_trace_value(turn_id)
        if not normalized_execution_id or not normalized_turn_id:
            return None

        from kait_os_main.core.common.session_turn_search_projection import (
            list_projected_turn_rows_by_trace,
        )

        projected_rows = await list_projected_turn_rows_by_trace(
            self.db,
            session_id=session_id,
            selector={
                "execution_id": normalized_execution_id,
                "turn_id": normalized_turn_id,
            },
            include_preceding_user_boundary=False,
        )
        for row in projected_rows:
            if str(getattr(row, "sender_type", "") or "").strip().lower() not in {
                "assistant",
                "ai",
            }:
                continue
            message_id = getattr(row, "message_id", None)
            if isinstance(message_id, UUID):
                return message_id
        return None

    async def save_conversation_turn(
        self,
        session_id: UUID,
        user_id: UUID,
        user_message,
        ai_response,
        ai_instance_id: UUID | None = None,
        user_attachments: list[dict] | None = None,
        ai_attachments: list[dict] | None = None,
        processing_time_ms: int | None = None,
        ai_instance_name: str | None = None,
        user_metadata: dict[str, Any] | None = None,
        ai_metadata: dict[str, Any] | None = None,
        canonical_turn_transcript: list[dict[str, Any]] | None = None,
    ) -> None:
        _ = (
            user_id,
            user_message,
            ai_response,
            ai_instance_id,
            user_attachments,
            ai_attachments,
            processing_time_ms,
            ai_instance_name,
        )
        selector = self._build_turn_trace_selector(
            user_metadata=user_metadata,
            ai_metadata=ai_metadata,
        )
        if not selector:
            raise ValueError(
                "save_conversation_turn no longer writes rows directly; execution/turn trace identity is required"
            )

        projected_rows = await self._list_projected_turn_rows(
            session_id=session_id,
            selector=selector,
        )
        if not projected_rows:
            raise ValueError(
                "save_conversation_turn found no projected chat_messages for the requested execution/turn trace"
            )

        has_user_projection = any(row.sender_type == "user" for row in projected_rows)
        has_assistant_projection = any(row.sender_type in {"assistant", "ai", "tool"} for row in projected_rows)
        expects_assistant_projection = bool(canonical_turn_transcript) or ai_response not in (None, "", [])
        expects_user_projection = user_message not in (None, "", [])

        if expects_user_projection and not has_user_projection:
            raise ValueError("save_conversation_turn verification failed: projected user row is missing")
        if expects_assistant_projection and not has_assistant_projection:
            raise ValueError("save_conversation_turn verification failed: projected assistant/tool rows are missing")

        projection_for_embedding = None
        try:
            from kait_os_main.core.common.session_turn_search_projection import (
                upsert_session_turn_search_projection,
            )

            begin_nested = getattr(self.db, "begin_nested", None)
            if callable(begin_nested):
                async with begin_nested():
                    projection_for_embedding = await upsert_session_turn_search_projection(self.db, rows=projected_rows)
            else:
                projection_for_embedding = await upsert_session_turn_search_projection(self.db, rows=projected_rows)
        except Exception as projection_exc:
            logger.warning(
                "[MessageRepository] session turn search projection skipped: session=%s selector=%s error=%s",
                session_id,
                selector,
                projection_exc,
                exc_info=True,
            )

        logger.info(
            "[MessageRepository] save_conversation_turn verified projected rows only: session=%s selector=%s rows=%d",
            session_id,
            selector,
            len(projected_rows),
        )
        await self.db.commit()

        # Session-scope vector indexing runs after the commit, never inside it.
        #
        # The projection write is a short, GIN-indexed local transaction; an
        # embedding call is a network round trip with an unbounded tail. Running
        # it inside the transaction would hold locks for the provider's latency
        # and could roll back a saved conversation because an embedding endpoint
        # was slow. Scheduling after commit also means the vector layer can be
        # off or broken without the conversation losing a single row.
        if projection_for_embedding is not None:
            try:
                from kait_os_main.core.common.session_turn_search_embedding import (
                    schedule_session_turn_search_embedding,
                )

                schedule_session_turn_search_embedding([projection_for_embedding])
            except Exception as embedding_exc:  # noqa: BLE001 - never break turn saving
                logger.warning(
                    "[MessageRepository] session turn embedding scheduling skipped: session=%s error=%s",
                    session_id,
                    embedding_exc,
                )
