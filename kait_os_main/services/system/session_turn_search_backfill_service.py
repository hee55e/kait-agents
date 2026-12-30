from __future__ import annotations

import logging
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from kait_os_main.core.common.session_history_read_model import rows_belong_to_same_turn
from kait_os_main.core.common.session_turn_search_projection import upsert_session_turn_search_projection
from kait_os_main.db_models.chat_memory import ChatMessage

logger = logging.getLogger(__name__)


@dataclass
class SessionTurnSearchBackfillReport:
    scanned_rows: int = 0
    candidate_turns: int = 0
    upserted_documents: int = 0
    skipped_clusters: int = 0
    skipped_with_reason: Counter[str] = field(default_factory=Counter)
    dry_run: bool = True
    include_user_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["skipped_with_reason"] = dict(self.skipped_with_reason)
        return payload


class SessionTurnSearchBackfillService:
    """Backfill derived session_turn_search_documents from projected chat rows.

    This service does not call embedding providers and does not own conversation
    history. It only materializes the local PostgreSQL FTS/trigram read model
    from existing durable chat_messages rows.
    """

    _TURN_SENDERS = {"user", "assistant", "ai", "tool"}
    _ASSISTANT_TOOL_SENDERS = {"assistant", "ai", "tool"}

    @staticmethod
    def _sender_type(row: Any) -> str:
        return str(getattr(row, "sender_type", "") or "").strip().lower()

    @staticmethod
    def _row_to_history_projection(row: Any) -> dict[str, Any]:
        sender_type = str(getattr(row, "sender_type", "") or "").strip().lower()
        role = "assistant" if sender_type in {"assistant", "ai"} else sender_type
        return {
            "role": role,
            "sender_type": sender_type,
            "message_metadata": getattr(row, "message_metadata", None),
            "message_order": getattr(row, "message_order", None),
        }

    @classmethod
    def _cluster_has_searchable_turn_payload(cls, cluster: list[Any]) -> bool:
        return any(cls._sender_type(row) in cls._ASSISTANT_TOOL_SENDERS for row in cluster)

    @classmethod
    def _rows_belong_to_current_cluster(cls, previous_row: Any, row: Any) -> bool:
        previous_sender = cls._sender_type(previous_row)
        sender = cls._sender_type(row)
        if previous_sender == "user" and sender in cls._ASSISTANT_TOOL_SENDERS:
            return True
        if previous_sender in cls._ASSISTANT_TOOL_SENDERS and sender in cls._ASSISTANT_TOOL_SENDERS:
            return rows_belong_to_same_turn(
                cls._row_to_history_projection(previous_row),
                cls._row_to_history_projection(row),
            )
        return False

    async def _flush_cluster(
        self,
        *,
        db: AsyncSession,
        cluster: list[Any],
        report: SessionTurnSearchBackfillReport,
        superseded_by_user: bool = False,
    ) -> None:
        if not cluster:
            return
        if not self._cluster_has_searchable_turn_payload(cluster) and not (
            report.include_user_only and superseded_by_user
        ):
            report.skipped_clusters += 1
            report.skipped_with_reason["user_only_cluster"] += 1
            return
        report.candidate_turns += 1
        if report.dry_run:
            return
        projection = await upsert_session_turn_search_projection(db, rows=cluster)
        if projection is None:
            report.skipped_clusters += 1
            report.skipped_with_reason["projection_not_buildable"] += 1
            return
        report.upserted_documents += 1

    async def run(
        self,
        *,
        db: AsyncSession,
        batch_size: int = 500,
        dry_run: bool = True,
        user_id: UUID | None = None,
        session_id: UUID | None = None,
        include_user_only: bool = False,
    ) -> SessionTurnSearchBackfillReport:
        # A scoped recovery can index user boundaries orphaned by a later
        # user input. Keep the fleet-wide backfill contract unchanged.
        if include_user_only and (user_id is None or session_id is None):
            raise ValueError("include_user_only requires user_id and session_id")
        report = SessionTurnSearchBackfillReport(dry_run=dry_run, include_user_only=include_user_only)
        scope = {
            "user_scoped": user_id is not None,
            "session_scoped": session_id is not None,
            "include_user_only": include_user_only,
        }
        logger.info(
            "session_turn_search_backfill_start scope=%s batch_size=%s dry_run=%s",
            scope,
            batch_size,
            dry_run,
        )

        pending_cluster: list[Any] = []
        last_cursor: tuple[UUID, int, UUID] | None = None
        next_progress_log = 10_000

        while True:
            stmt: Select = (
                select(ChatMessage)
                .options(
                    load_only(
                        ChatMessage.message_id,
                        ChatMessage.session_id,
                        ChatMessage.ai_instance_id,
                        ChatMessage.user_id,
                        ChatMessage.message_order,
                        ChatMessage.sender_type,
                        ChatMessage.content,
                        ChatMessage.timestamp,
                        ChatMessage.message_metadata,
                        ChatMessage.tool_calls,
                        ChatMessage.tool_call_id,
                    )
                )
                .where(ChatMessage.sender_type.in_(tuple(sorted(self._TURN_SENDERS))))
                .order_by(ChatMessage.session_id, ChatMessage.message_order, ChatMessage.message_id)
                .limit(max(int(batch_size), 1))
            )
            if user_id is not None:
                stmt = stmt.where(ChatMessage.user_id == user_id)
            if session_id is not None:
                stmt = stmt.where(ChatMessage.session_id == session_id)
            if last_cursor is not None:
                cursor_session_id, cursor_message_order, cursor_message_id = last_cursor
                stmt = stmt.where(
                    or_(
                        ChatMessage.session_id > cursor_session_id,
                        and_(
                            ChatMessage.session_id == cursor_session_id,
                            ChatMessage.message_order > cursor_message_order,
                        ),
                        and_(
                            ChatMessage.session_id == cursor_session_id,
                            ChatMessage.message_order == cursor_message_order,
                            ChatMessage.message_id > cursor_message_id,
                        ),
                    )
                )

            rows = list((await db.execute(stmt)).scalars().all())
            if not rows:
                break

            report.scanned_rows += len(rows)
            tail = rows[-1]
            last_cursor = (
                tail.session_id,
                int(tail.message_order or 0),
                tail.message_id,
            )
            if report.scanned_rows >= next_progress_log:
                logger.info(
                    "session_turn_search_backfill_progress scope=%s scanned_rows=%s candidate_turns=%s upserted_documents=%s skipped_clusters=%s",
                    scope,
                    report.scanned_rows,
                    report.candidate_turns,
                    report.upserted_documents,
                    report.skipped_clusters,
                )
                next_progress_log += 10_000

            for row in rows:
                sender = self._sender_type(row)
                if sender not in self._TURN_SENDERS:
                    continue

                if not pending_cluster:
                    pending_cluster = [row]
                    continue

                previous = pending_cluster[-1]
                if row.session_id == previous.session_id and self._rows_belong_to_current_cluster(previous, row):
                    pending_cluster.append(row)
                    continue

                await self._flush_cluster(
                    db=db, cluster=pending_cluster, report=report,
                    superseded_by_user=(row.session_id == previous.session_id and sender == "user"),
                )
                pending_cluster = [row]

        if pending_cluster:
            await self._flush_cluster(db=db, cluster=pending_cluster, report=report)

        logger.info(
            "session_turn_search_backfill_complete scope=%s scanned_rows=%s candidate_turns=%s upserted_documents=%s skipped_clusters=%s",
            scope,
            report.scanned_rows,
            report.candidate_turns,
            report.upserted_documents,
            report.skipped_clusters,
        )
        return report


_session_turn_search_backfill_service = SessionTurnSearchBackfillService()


def get_session_turn_search_backfill_service() -> SessionTurnSearchBackfillService:
    return _session_turn_search_backfill_service
