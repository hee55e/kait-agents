from __future__ import annotations

import logging
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Select, String, and_, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from kait_os_main.core.common.metadata_persistence import sanitize_message_metadata_for_persistence
from kait_os_main.core.common.session_history_read_model import rows_belong_to_same_turn
from kait_os_main.core.common.token_usage import (
    build_token_grid_payload,
    build_token_usage_payload,
    extract_observed_usage_from_metadata,
    metadata_has_total_only_usage,
)
from kait_os_main.core.common.repositories.token_ledger_repository import TokenLedgerRepository
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.token_ledger import TokenLedgerEntry

logger = logging.getLogger(__name__)


@dataclass
class TokenLedgerBackfillReport:
    scanned_rows: int = 0
    candidate_rows: int = 0
    inserted_rows: int = 0
    updated_rows: int = 0
    skipped_rows: int = 0
    corrupted_rows: int = 0
    unresolved_rows: int = 0
    skipped_with_reason: Counter[str] = field(default_factory=Counter)
    unresolved_reasons: Counter[str] = field(default_factory=Counter)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["skipped_with_reason"] = dict(self.skipped_with_reason)
        payload["unresolved_reasons"] = dict(self.unresolved_reasons)
        return payload


class TokenLedgerBackfillService:
    _ASSISTANT_SENDERS = {"assistant", "ai"}
    _TURN_SENDERS = {"assistant", "ai", "tool", "user"}

    @staticmethod
    def _usage_candidate_clause(*, dialect_name: str | None) -> Any:
        if dialect_name == "sqlite":
            return or_(
                func.json_extract(ChatMessage.message_metadata, "$.token_usage").is_not(None),
                func.json_extract(ChatMessage.message_metadata, "$.canonical_turn_transcript").is_not(None),
            )
        if dialect_name == "postgresql":
            return or_(
                ChatMessage.message_metadata.op("?")(literal("token_usage", type_=String())),
                ChatMessage.message_metadata.op("?")(literal("canonical_turn_transcript", type_=String())),
            )
        return or_(
            ChatMessage.message_metadata["token_usage"].is_not(None),
            ChatMessage.message_metadata["canonical_turn_transcript"].is_not(None),
        )

    @classmethod
    def _scan_clause(cls, *, dialect_name: str | None) -> Any:
        return or_(
            ChatMessage.sender_type.in_(tuple(cls._ASSISTANT_SENDERS | {"user"})),
            and_(
                ChatMessage.sender_type == "tool",
                cls._usage_candidate_clause(dialect_name=dialect_name),
            ),
        )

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
    def _cluster_usage_source(cls, cluster: list[Any]) -> tuple[Any | None, str | None]:
        for row in reversed(cluster):
            metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
            sanitized = sanitize_message_metadata_for_persistence(metadata)
            observed_usage = extract_observed_usage_from_metadata(sanitized)
            if observed_usage:
                return row, None
            if metadata_has_total_only_usage(metadata):
                return None, "total_only_usage"
        return None, "missing_usage"

    @classmethod
    def _cluster_anchor(cls, cluster: list[Any], *, usage_source: Any | None = None) -> Any | None:
        if usage_source is not None:
            sender_type = str(getattr(usage_source, "sender_type", "") or "").strip().lower()
            if sender_type in cls._ASSISTANT_SENDERS:
                return usage_source
        for row in cluster:
            sender_type = str(getattr(row, "sender_type", "") or "").strip().lower()
            if sender_type in cls._ASSISTANT_SENDERS:
                return row
        return None

    @classmethod
    def _cluster_assistant_message_ids(cls, cluster: list[Any]) -> list[UUID]:
        message_ids: list[UUID] = []
        for row in cluster:
            sender_type = str(getattr(row, "sender_type", "") or "").strip().lower()
            message_id = getattr(row, "message_id", None)
            if sender_type in cls._ASSISTANT_SENDERS and isinstance(message_id, UUID):
                message_ids.append(message_id)
        return message_ids

    async def _list_existing_cluster_entries(
        self,
        *,
        token_repo: TokenLedgerRepository,
        session_id: UUID,
        assistant_message_ids: list[UUID],
        iteration: int | None,
    ) -> list[TokenLedgerEntry]:
        if not assistant_message_ids:
            return []
        stmt = (
            select(TokenLedgerEntry)
            .where(
                TokenLedgerEntry.session_id == session_id,
                TokenLedgerEntry.message_id.in_(assistant_message_ids),
                TokenLedgerEntry.iteration == iteration,
            )
            .order_by(TokenLedgerEntry.created_at.desc(), TokenLedgerEntry.ledger_id.desc())
        )
        result = await token_repo.db.execute(stmt)
        return list(result.scalars().all())

    async def _flush_cluster(
        self,
        *,
        cluster: list[Any],
        token_repo: TokenLedgerRepository,
        report: TokenLedgerBackfillReport,
        dry_run: bool,
    ) -> None:
        if not cluster:
            return

        usage_source, unresolved_reason = self._cluster_usage_source(cluster)
        if usage_source is None:
            if unresolved_reason == "total_only_usage":
                report.corrupted_rows += 1
                report.unresolved_rows += 1
                report.unresolved_reasons["total_only_usage"] += 1
            else:
                report.skipped_rows += 1
                report.skipped_with_reason[unresolved_reason or "missing_usage"] += 1
            return

        anchor = self._cluster_anchor(cluster, usage_source=usage_source)
        if anchor is None:
            report.skipped_rows += 1
            report.skipped_with_reason["cluster_without_assistant_anchor"] += 1
            return

        source_metadata = usage_source.message_metadata if isinstance(usage_source.message_metadata, dict) else {}
        sanitized_metadata = sanitize_message_metadata_for_persistence(source_metadata)
        observed_usage = extract_observed_usage_from_metadata(sanitized_metadata)
        if not observed_usage:
            report.unresolved_rows += 1
            report.unresolved_reasons["missing_observed_usage_after_sanitize"] += 1
            return

        token_usage = sanitized_metadata.get("token_usage")
        if not isinstance(token_usage, dict):
            token_usage = build_token_usage_payload(usage=observed_usage or None)
        if not isinstance(token_usage, dict):
            report.unresolved_rows += 1
            report.unresolved_reasons["missing_token_usage_payload"] += 1
            return

        iteration = token_usage.get("iteration") if isinstance(token_usage.get("iteration"), int) else None
        turn_index = ((anchor.message_order // 2) + 1) if anchor.message_order is not None else None
        desired_entry_key = token_repo._build_entry_key(
            session_id=anchor.session_id,
            message_id=anchor.message_id,
            turn_index=turn_index,
            iteration=iteration,
        )
        report.candidate_rows += 1
        if dry_run:
            return

        existing = await token_repo._get_entry_by_key(entry_key=desired_entry_key)
        assistant_message_ids = self._cluster_assistant_message_ids(cluster)
        cluster_entries = await self._list_existing_cluster_entries(
            token_repo=token_repo,
            session_id=anchor.session_id,
            assistant_message_ids=assistant_message_ids,
            iteration=iteration,
        )
        if len(cluster_entries) > 1:
            report.unresolved_rows += 1
            report.unresolved_reasons["duplicate_cluster_entries"] += 1
            return
        cluster_existing = cluster_entries[0] if cluster_entries else None
        if (
            existing is not None
            and cluster_existing is not None
            and cluster_existing.ledger_id != existing.ledger_id
        ):
            report.unresolved_rows += 1
            report.unresolved_reasons["duplicate_cluster_entries"] += 1
            return
        if existing is None and cluster_existing is not None and cluster_existing.entry_key != desired_entry_key:
            cluster_existing.entry_key = desired_entry_key
            cluster_existing.ai_instance_id = anchor.ai_instance_id
            cluster_existing.message_id = anchor.message_id
            cluster_existing.sender_type = "assistant"
            cluster_existing.message_order = anchor.message_order
            cluster_existing.turn_index = turn_index
            cluster_existing.iteration = iteration
            cluster_existing.input_tokens = int(observed_usage.get("input_tokens", 0) or 0)
            cluster_existing.output_tokens = int(observed_usage.get("output_tokens", 0) or 0)
            cluster_existing.total_tokens = int(
                observed_usage.get(
                    "total_tokens",
                    int(observed_usage.get("input_tokens", 0) or 0) + int(observed_usage.get("output_tokens", 0) or 0),
                )
                or 0
            )
            cluster_existing.cached_tokens = int(observed_usage.get("cached_tokens", 0) or 0)
            cluster_existing.reasoning_tokens = int(observed_usage.get("reasoning_tokens", 0) or 0)
            cluster_existing.token_usage = token_usage
            cluster_existing.token_grid = build_token_grid_payload(token_usage) if isinstance(token_usage, dict) else None
            await token_repo.db.flush()
            report.updated_rows += 1
            return
        if existing is None and cluster_existing is not None and cluster_existing.entry_key == desired_entry_key:
            existing = cluster_existing
        entry = await token_repo.upsert_entry(
            session_id=anchor.session_id,
            user_id=anchor.user_id,
            ai_instance_id=anchor.ai_instance_id,
            sender_type="assistant",
            message_id=anchor.message_id,
            message_order=anchor.message_order,
            turn_index=turn_index,
            iteration=iteration,
            usage=observed_usage,
            token_usage=token_usage,
            token_grid=build_token_grid_payload(token_usage) if isinstance(token_usage, dict) else None,
        )
        if entry is None:
            report.unresolved_rows += 1
            report.unresolved_reasons["ledger_write_returned_none"] += 1
            return
        if existing is None:
            report.inserted_rows += 1
        else:
            report.updated_rows += 1

    async def run(
        self,
        *,
        db: AsyncSession,
        batch_size: int = 200,
        dry_run: bool = True,
        user_id: UUID | None = None,
    ) -> TokenLedgerBackfillReport:
        report = TokenLedgerBackfillReport()
        token_repo = TokenLedgerRepository(db)
        dialect_name = db.bind.dialect.name if db.bind is not None else None
        user_scope = str(user_id) if user_id is not None else "all"
        logger.info(
            "token_ledger_backfill_start user_id=%s batch_size=%s dry_run=%s dialect=%s",
            user_scope,
            batch_size,
            dry_run,
            dialect_name or "unknown",
        )

        pending_cluster: list[Any] = []
        last_session_id: UUID | None = None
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
                        ChatMessage.message_metadata,
                    )
                )
                .where(self._scan_clause(dialect_name=dialect_name))
                .order_by(ChatMessage.session_id, ChatMessage.message_order, ChatMessage.message_id)
                .limit(max(batch_size, 1))
            )
            if user_id is not None:
                stmt = stmt.where(ChatMessage.user_id == user_id)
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
                    "token_ledger_backfill_progress user_id=%s scanned_rows=%s candidate_rows=%s corrupted_rows=%s unresolved_rows=%s",
                    user_scope,
                    report.scanned_rows,
                    report.candidate_rows,
                    report.corrupted_rows,
                    report.unresolved_rows,
                )
                next_progress_log += 10_000

            for row in rows:
                sender_type = str(getattr(row, "sender_type", "") or "").strip().lower()
                if sender_type not in self._TURN_SENDERS:
                    continue

                if sender_type == "user":
                    if pending_cluster:
                        await self._flush_cluster(
                            cluster=pending_cluster,
                            token_repo=token_repo,
                            report=report,
                            dry_run=dry_run,
                        )
                        pending_cluster = []
                    last_session_id = row.session_id
                    continue

                if pending_cluster and row.session_id != last_session_id:
                    await self._flush_cluster(
                        cluster=pending_cluster,
                        token_repo=token_repo,
                        report=report,
                        dry_run=dry_run,
                    )
                    pending_cluster = []

                if not pending_cluster:
                    pending_cluster = [row]
                    last_session_id = row.session_id
                    continue

                if rows_belong_to_same_turn(
                    self._row_to_history_projection(pending_cluster[-1]),
                    self._row_to_history_projection(row),
                ):
                    pending_cluster.append(row)
                    last_session_id = row.session_id
                    continue

                await self._flush_cluster(
                    cluster=pending_cluster,
                    token_repo=token_repo,
                    report=report,
                    dry_run=dry_run,
                )
                pending_cluster = [row]
                last_session_id = row.session_id

        if pending_cluster:
            await self._flush_cluster(
                cluster=pending_cluster,
                token_repo=token_repo,
                report=report,
                dry_run=dry_run,
            )

        logger.info(
            "token_ledger_backfill_complete user_id=%s scanned_rows=%s candidate_rows=%s inserted_rows=%s updated_rows=%s skipped_rows=%s corrupted_rows=%s unresolved_rows=%s",
            user_scope,
            report.scanned_rows,
            report.candidate_rows,
            report.inserted_rows,
            report.updated_rows,
            report.skipped_rows,
            report.corrupted_rows,
            report.unresolved_rows,
        )
        return report


_token_ledger_backfill_service = TokenLedgerBackfillService()


def get_token_ledger_backfill_service() -> TokenLedgerBackfillService:
    return _token_ledger_backfill_service
