from __future__ import annotations

import logging
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from kait_os_main.core.common.corpus_search_projection import upsert_corpus_search_projection
from kait_os_main.core.corpus.context_projection import context_projection_matches_scope
from kait_os_main.core.corpus.utils.vfs_paths import (
    infer_kind_from_imprint_type,
    path_is_within_root,
    resolve_vfs_path_from_imprint,
)
from kait_os_main.db_models.models import NeuralImprint

logger = logging.getLogger(__name__)


@dataclass
class CorpusSearchBackfillReport:
    scanned_imprints: int = 0
    candidate_documents: int = 0
    upserted_documents: int = 0
    skipped_documents: int = 0
    skipped_with_reason: Counter[str] = field(default_factory=Counter)
    dry_run: bool = True
    scoped_counts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["skipped_with_reason"] = dict(self.skipped_with_reason)
        return payload


class CorpusSearchBackfillService:
    """Backfill derived corpus_search_documents from NeuralImprint rows.

    This is a local PostgreSQL FTS/trigram read-model materializer only. It does
    not call embedding/vector providers and does not change corpus durable truth.
    """

    @staticmethod
    def _is_tag_imprint(imprint: Any) -> bool:
        return str(getattr(imprint, "node_type", "") or "").strip().lower() == "tag"

    @staticmethod
    def _is_dir_imprint(imprint: Any) -> bool:
        metadata = getattr(imprint, "imprint_metadata", None) or {}
        if isinstance(metadata, dict) and "is_dir" in metadata:
            return bool(metadata.get("is_dir"))
        return str(getattr(imprint, "node_type", "") or "").strip().lower() == "folder"

    @classmethod
    def _row_matches_scope(
        cls,
        imprint: NeuralImprint,
        *,
        kind: str,
        path_prefix: str | None,
        projection_scope: str,
        include_dirs: bool,
        include_tags: bool,
    ) -> tuple[bool, str | None]:
        if cls._is_tag_imprint(imprint) and not include_tags:
            return False, "tag_excluded"
        if cls._is_dir_imprint(imprint) and not include_dirs:
            return False, "dir_excluded"
        if kind != "all" and infer_kind_from_imprint_type(getattr(imprint, "imprint_type", None)) != kind:
            return False, "kind_excluded"
        if not context_projection_matches_scope(
            getattr(imprint, "context_projection", None),
            projection_scope,
            is_on=getattr(imprint, "is_on", False),
        ):
            return False, "projection_scope_excluded"
        if path_prefix and not path_is_within_root(resolve_vfs_path_from_imprint(imprint), path_prefix):
            return False, "path_prefix_excluded"
        return True, None

    async def measure_scope(
        self,
        *,
        db: AsyncSession,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> dict[str, Any]:
        stmt = select(
            func.count(NeuralImprint.imprint_id).label("total"),
            func.count(NeuralImprint.imprint_id).filter(NeuralImprint.context_projection == "content").label("content_projection"),
            func.count(NeuralImprint.imprint_id).filter(NeuralImprint.context_projection == "index").label("index_projection"),
            func.count(NeuralImprint.imprint_id).filter(NeuralImprint.context_projection == "none").label("none_projection"),
            func.count(NeuralImprint.imprint_id).filter(NeuralImprint.node_type == "folder").label("folders"),
            func.count(NeuralImprint.imprint_id).filter(NeuralImprint.node_type == "tag").label("tags"),
        )
        if user_id is not None:
            stmt = stmt.where(NeuralImprint.user_id == user_id)
        if processor_id is not None:
            stmt = stmt.where(NeuralImprint.processor_id == processor_id)
        row = (await db.execute(stmt)).one()
        total = int(row.total or 0)
        content = int(row.content_projection or 0)
        index = int(row.index_projection or 0)
        none = int(row.none_projection or 0)
        folders = int(row.folders or 0)
        tags = int(row.tags or 0)
        return {
            "total_imprints": total,
            "content_imprints": content,
            "index_imprints": index,
            "none_imprints": none,
            "folder_nodes": folders,
            "tag_nodes": tags,
            "searchable_default_scope_estimate": max(0, total - folders - tags),
        }

    async def run(
        self,
        *,
        db: AsyncSession,
        batch_size: int = 500,
        dry_run: bool = True,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
        kind: str = "all",
        path_prefix: str | None = None,
        projection_scope: str = "all",
        include_dirs: bool = True,
        include_tags: bool = True,
    ) -> CorpusSearchBackfillReport:
        report = CorpusSearchBackfillReport(dry_run=dry_run)
        report.scoped_counts = await self.measure_scope(db=db, user_id=user_id, processor_id=processor_id)
        scope = {
            "user_id": str(user_id) if user_id is not None else None,
            "processor_id": str(processor_id) if processor_id is not None else None,
            "kind": kind,
            "path_prefix": path_prefix,
            "projection_scope": projection_scope,
            "include_dirs": include_dirs,
            "include_tags": include_tags,
        }
        logger.info("corpus_search_backfill_start scope=%s batch_size=%s dry_run=%s", scope, batch_size, dry_run)

        last_cursor: tuple[UUID, UUID, UUID] | None = None
        next_progress_log = 10_000

        while True:
            stmt: Select = (
                select(NeuralImprint)
                .options(
                    load_only(
                        NeuralImprint.imprint_id,
                        NeuralImprint.user_id,
                        NeuralImprint.processor_id,
                        NeuralImprint.imprint_type,
                        NeuralImprint.name,
                        NeuralImprint.content,
                        NeuralImprint.imprint_metadata,
                        NeuralImprint.is_on,
                        NeuralImprint.node_type,
                        NeuralImprint.context_projection,
                        NeuralImprint.embedding_status,
                        NeuralImprint.vector_id,
                        NeuralImprint.embed_enabled,
                    )
                )
                .order_by(NeuralImprint.user_id, NeuralImprint.processor_id, NeuralImprint.imprint_id)
                .limit(max(int(batch_size), 1))
            )
            if user_id is not None:
                stmt = stmt.where(NeuralImprint.user_id == user_id)
            if processor_id is not None:
                stmt = stmt.where(NeuralImprint.processor_id == processor_id)
            if last_cursor is not None:
                cursor_user_id, cursor_processor_id, cursor_imprint_id = last_cursor
                stmt = stmt.where(
                    or_(
                        NeuralImprint.user_id > cursor_user_id,
                        and_(NeuralImprint.user_id == cursor_user_id, NeuralImprint.processor_id > cursor_processor_id),
                        and_(
                            NeuralImprint.user_id == cursor_user_id,
                            NeuralImprint.processor_id == cursor_processor_id,
                            NeuralImprint.imprint_id > cursor_imprint_id,
                        ),
                    )
                )

            rows = list((await db.execute(stmt)).scalars().all())
            if not rows:
                break
            report.scanned_imprints += len(rows)
            tail = rows[-1]
            last_cursor = (tail.user_id, tail.processor_id, tail.imprint_id)

            for imprint in rows:
                matched, skip_reason = self._row_matches_scope(
                    imprint,
                    kind=kind,
                    path_prefix=path_prefix,
                    projection_scope=projection_scope,
                    include_dirs=include_dirs,
                    include_tags=include_tags,
                )
                if not matched:
                    report.skipped_documents += 1
                    report.skipped_with_reason[skip_reason or "scope_excluded"] += 1
                    continue
                report.candidate_documents += 1
                if report.dry_run:
                    continue
                projection = await upsert_corpus_search_projection(db, imprint=imprint)
                if projection is None:
                    report.skipped_documents += 1
                    report.skipped_with_reason["projection_not_buildable"] += 1
                    continue
                report.upserted_documents += 1

            if report.scanned_imprints >= next_progress_log:
                logger.info(
                    "corpus_search_backfill_progress scope=%s scanned=%s candidates=%s upserted=%s skipped=%s",
                    scope,
                    report.scanned_imprints,
                    report.candidate_documents,
                    report.upserted_documents,
                    report.skipped_documents,
                )
                next_progress_log += 10_000

        logger.info(
            "corpus_search_backfill_complete scope=%s scanned=%s candidates=%s upserted=%s skipped=%s",
            scope,
            report.scanned_imprints,
            report.candidate_documents,
            report.upserted_documents,
            report.skipped_documents,
        )
        return report


_corpus_search_backfill_service = CorpusSearchBackfillService()


def get_corpus_search_backfill_service() -> CorpusSearchBackfillService:
    return _corpus_search_backfill_service
