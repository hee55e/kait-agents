from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.core.corpus.asset_contract import is_asset_context_admitted
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit as ProcessorUnitModel
from kait_os_main.db_models.user import User as UserModel
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context import ContextPart
from kait_os_main.core.corpus.utils.vfs_paths import repair_imprint_vfs_metadata_from_structure

from kait_os_main.core.corpus.context_projection import (
    CONTEXT_PROJECTION_INDEX,
    is_context_content_projection,
    is_context_index_visible_projection,
    normalize_context_projection,
)
from ..corpus_filter.corpus_filter import _ImprintBuckets
from ..corpus_filter.corpus_filter import CorpusFilter
from ..corpus_filter.corpus_filter_formatting import TaskRouteContextBudget, build_corpus_recall_routes

logger = logging.getLogger(__name__)


class UserCorpusFilter(CorpusFilter):
    """
    User-scoped corpus filter.

    Injects active corpus entries from user-level corpus processors so any AI
    that includes this filter gets the same baseline corpus context.
    """

    filter_type = "user_corpus"
    # Keep the inherited runtime requirement explicit: production dispatch
    # always supplies an isolated, execute-capable DB session.
    requires_database = True

    async def apply(
        self,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        user_id: UUID = None,
        config: dict[str, Any] = None,
    ) -> list[ContextPart]:
        config = config or {}
        rag_preset = str(config.get("rag_preset", "off") or "off").strip().lower()

        if not user_id:
            logger.warning("UserCorpusFilter: user_id is required")
            return []

        target_processor_ids = await self._resolve_target_processor_ids(user_id=user_id, config=config)
        if not target_processor_ids:
            logger.info("UserCorpusFilter: no user corpus processors resolved")
            return []

        try:
            context_parts: list[str] = []
            all_imprint_ids: set[UUID] = set()
            buckets = await self._load_user_imprint_buckets(user_id=user_id, processor_ids=target_processor_ids)
            route_deadlines = TaskRouteContextBudget(deadline_only=True)
            for item in buckets.all_imprints:
                route_deadlines.consume(item)

            self._append_index_sections(context_parts=context_parts, all_imprint_ids=all_imprint_ids, buckets=buckets)

            if buckets.active_imprints:
                await self._append_related_section(
                    context_parts=context_parts,
                    active_imprints=buckets.active_imprints,
                    user_id=user_id,
                    processor_ids=target_processor_ids,
                    task_routes=route_deadlines,
                )

            content = "\n\n".join(context_parts)
            if not content:
                return []

            content_body_count = sum(
                1 for item in buckets.active_imprints if self._has_context_body(item)
            )
            index_routes = build_corpus_recall_routes(
                buckets.inactive_imprints,
                entry_limit=500,
            )
            index_rendered_count = sum(len(row["entries"]) for row in index_routes)
            index_omitted_count = max(0, len(buckets.inactive_imprints) - index_rendered_count)
            return [
                ContextPart(
                    type="system_prompt",
                    content=content,
                    metadata={
                        "source_filter": "user_corpus_filter",
                        **({"task_route_valid_until": route_deadlines.valid_until} if route_deadlines.valid_until else {}),
                        "projection_mode": "stable",
                        "stable_projection_version": "user-corpus-stable-filter-v2",
                        "rag_preset": rag_preset,
                        "processor_count": len(target_processor_ids),
                        "active_count": len(buckets.active_imprints),
                        "inactive_count": len(buckets.inactive_imprints),
                        "hidden_count": len(buckets.hidden_imprints),
                        "semantic_ready_count": len(buckets.semantic_ready_imprints),
                        "content_body_count": content_body_count,
                        "empty_content_count": len(buckets.active_imprints) - content_body_count,
                        "index_route_count": len(index_routes),
                        "index_entry_count": len(buckets.inactive_imprints),
                        "index_rendered_count": index_rendered_count,
                        "index_omitted_count": index_omitted_count,
                        "index_router_complete": index_omitted_count == 0,
                        "index_router_entry_limit": 500,
                        "stable_context_chars": len(content),
                    },
                )
            ]
        except Exception as exc:
            logger.error("UserCorpusFilter apply failed: %s", exc, exc_info=True)
            return []

    async def _resolve_target_processor_ids(self, *, user_id: UUID, config: dict[str, Any]) -> list[UUID]:
        configured_ids = self._coerce_uuid_list(config.get("processor_ids"))
        if configured_ids:
            return configured_ids

        selection_mode = str(config.get("selection_mode", "profile_or_all")).strip().lower()
        profile_key = str(config.get("profile_key", "user_corpus_processor_ids")).strip() or "user_corpus_processor_ids"
        profile_ids = await self._resolve_profile_processor_ids(user_id=user_id, profile_key=profile_key)
        if profile_ids:
            return profile_ids
        if selection_mode == "profile":
            return []

        return await self._list_user_corpus_processor_ids(user_id=user_id)

    async def _resolve_profile_processor_ids(self, *, user_id: UUID, profile_key: str) -> list[UUID]:
        profile_data: dict[str, Any] = {}
        try:
            result = await self.db.execute(select(UserModel.profile_data).where(UserModel.user_id == user_id))
            raw_profile = result.scalar_one_or_none()
            if isinstance(raw_profile, dict):
                profile_data = raw_profile
        except Exception as exc:
            logger.warning("UserCorpusFilter: failed to load profile_data: %s", exc)
            return []

        candidate_values = [
            profile_data.get(profile_key),
            profile_data.get("user_corpus_processor_ids"),
            profile_data.get("user_corpus_processor_id"),
            profile_data.get("default_user_corpus_processor_id"),
        ]

        resolved: list[UUID] = []
        for value in candidate_values:
            resolved.extend(self._coerce_uuid_list(value))

        if not resolved:
            return []

        # Keep only current user's corpus processors.
        valid_ids = set(await self._list_user_corpus_processor_ids(user_id=user_id))
        return [processor_id for processor_id in self._dedupe_uuid_list(resolved) if processor_id in valid_ids]

    async def _list_user_corpus_processor_ids(self, *, user_id: UUID) -> list[UUID]:
        result = await self.db.execute(
            select(ProcessorUnitModel.processor_id)
            .where(ProcessorUnitModel.user_id == user_id)
            .where(func.lower(ProcessorUnitModel.processor_type) == "corpus")
            .order_by(ProcessorUnitModel.updated_at.desc())
        )
        return [row[0] for row in result.all() if row and row[0]]

    async def _load_user_imprint_buckets(self, *, user_id: UUID, processor_ids: list[UUID]) -> _ImprintBuckets:
        if self.db is None or not hasattr(self.db, "execute"):
            all_imprints: list[Any] = []
            for processor_id in processor_ids:
                bucket = await self._load_imprint_buckets(processor_id=processor_id, user_id=user_id)
                all_imprints.extend(bucket.all_imprints)

            deduped: dict[UUID, Any] = {}
            for imprint in all_imprints:
                imprint_id = getattr(imprint, "imprint_id", None)
                if isinstance(imprint_id, UUID):
                    deduped[imprint_id] = imprint

            merged_imprints = list(deduped.values()) if deduped else all_imprints
            raw_visible = [
                item
                for item in merged_imprints
                if is_asset_context_admitted(getattr(item, "imprint_metadata", None))
            ]
            active_imprints = [item for item in raw_visible if is_context_content_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False))]
            inactive_imprints = [item for item in raw_visible if normalize_context_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False)) == CONTEXT_PROJECTION_INDEX]
            hidden_imprints = [item for item in raw_visible if not is_context_index_visible_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False))]
            projected_imprints = [item for item in raw_visible if is_context_index_visible_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False))]
            semantic_ready_imprints = [
                item
                for item in active_imprints
                if bool(getattr(item, "embed_enabled", False))
                and str(getattr(item, "embedding_status", "raw")).strip().lower() in {"embedded", "mined"}
            ]
            return _ImprintBuckets(
                all_imprints=projected_imprints,
                active_imprints=active_imprints,
                inactive_imprints=inactive_imprints,
                hidden_imprints=hidden_imprints,
                semantic_ready_imprints=semantic_ready_imprints,
            )

        imprint_summaries = await crud_corpus.list_imprint_summaries_for_processors(
            db=self.db,
            user_id=user_id,
            processor_ids=processor_ids,
        )
        try:
            edges = await crud_corpus.get_edges_by_processors_scoped(
                db=self.db,
                user_id=user_id,
                processor_ids=processor_ids,
            )
        except Exception as exc:
            logger.warning("UserCorpusFilter: failed to load corpus edges for VFS repair: %s", exc)
            edges = []
        repair_imprint_vfs_metadata_from_structure(imprint_summaries, edges)

        deduped: dict[UUID, Any] = {}
        for imprint in imprint_summaries:
            imprint_id = getattr(imprint, "imprint_id", None)
            if isinstance(imprint_id, UUID):
                deduped[imprint_id] = imprint

        merged_summaries = list(deduped.values()) if deduped else imprint_summaries
        summary_ids = [
            item.imprint_id
            for item in merged_summaries
            if isinstance(getattr(item, "imprint_id", None), UUID)
        ]
        current_map = await crud_corpus.get_imprints_by_ids_for_processors_scoped(
            db=self.db,
            user_id=user_id,
            processor_ids=processor_ids,
            imprint_ids=summary_ids,
            context_lock=True,
        )
        current_imprints = [
            current_map[imprint_id]
            for imprint_id in summary_ids
            if imprint_id in current_map
        ]
        repair_imprint_vfs_metadata_from_structure(current_imprints, edges)
        current_visible_imprints = [
            item
            for item in current_imprints
            if not self._is_tag_imprint(item)
            and is_asset_context_admitted(getattr(item, "imprint_metadata", None))
        ]
        active_imprints = [
            item
            for item in current_visible_imprints
            if is_context_content_projection(
                getattr(item, "context_projection", None),
                is_on=getattr(item, "is_on", False),
            )
        ]
        inactive_imprints = [
            item
            for item in current_visible_imprints
            if normalize_context_projection(
                getattr(item, "context_projection", None),
                is_on=getattr(item, "is_on", False),
            )
            == CONTEXT_PROJECTION_INDEX
        ]
        hidden_imprints = [
            item
            for item in current_visible_imprints
            if not is_context_index_visible_projection(
                getattr(item, "context_projection", None),
                is_on=getattr(item, "is_on", False),
            )
        ]
        semantic_ready_imprints = [
            item
            for item in active_imprints
            if bool(getattr(item, "embed_enabled", False))
            and str(getattr(item, "embedding_status", "raw")).strip().lower()
            in {"embedded", "mined"}
        ]
        merged_imprints = self._merge_imprint_views(active_imprints, inactive_imprints)

        logger.debug(
            "UserCorpusFilter: processors=%d total=%d active=%d semantic_ready=%d",
            len(processor_ids),
            len(merged_imprints),
            len(active_imprints),
            len(semantic_ready_imprints),
        )
        return _ImprintBuckets(
            all_imprints=merged_imprints,
            active_imprints=active_imprints,
            inactive_imprints=inactive_imprints,
            hidden_imprints=hidden_imprints,
            semantic_ready_imprints=semantic_ready_imprints,
        )

    @staticmethod
    def _coerce_uuid_list(value: Any) -> list[UUID]:
        if value is None:
            return []
        if isinstance(value, UUID):
            return [value]
        if isinstance(value, str):
            try:
                return [UUID(value.strip())]
            except (ValueError, AttributeError):
                return []
        if isinstance(value, list):
            parsed: list[UUID] = []
            for item in value:
                parsed.extend(UserCorpusFilter._coerce_uuid_list(item))
            return parsed
        return []

    @staticmethod
    def _dedupe_uuid_list(values: list[UUID]) -> list[UUID]:
        seen: set[UUID] = set()
        deduped: list[UUID] = []
        for value in values:
            if value in seen:
                continue
            seen.add(value)
            deduped.append(value)
        return deduped
