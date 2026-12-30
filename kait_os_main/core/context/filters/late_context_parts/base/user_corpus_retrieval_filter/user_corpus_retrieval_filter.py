"""Query-sensitive user-corpus retrieval projected beside the current input."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.late_context_parts.base.corpus_retrieval_filter.corpus_retrieval_filter import (
    resolve_selected_retrieval_config,
    resolve_selected_retrieval_settings,
)
from kait_os_main.core.context.filters.system_prompt_parts.base.user_corpus_filter.user_corpus_filter import (
    UserCorpusFilter,
)
from kait_os_main.core.corpus.asset_contract import is_asset_context_admitted, project_task_route
from datetime import datetime
from kait_os_main.core.corpus.context_projection import (
    CONTEXT_PROJECTION_CONTENT,
    CONTEXT_PROJECTION_INDEX,
    CONTEXT_PROJECTION_NONE,
    normalize_context_projection,
)
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.db_session_state import release_read_phase

logger = logging.getLogger(__name__)

_RETRIEVAL_PROJECTIONS = {CONTEXT_PROJECTION_INDEX, CONTEXT_PROJECTION_NONE}
_RETRIEVAL_READY_STATUSES = {"embedded", "mined"}


class UserCorpusRetrievalFilter(UserCorpusFilter):
    """Return query-specific user-corpus matches as one ``late_context`` part.

    ``UserCorpusFilter`` remains the stable system-context producer. This derived
    filter reuses only its user-corpus membership helpers; it never calls or
    replays the stable filter's ``apply`` path. Embedded ``index`` and ``none``
    entries are eligible, while stable ``content`` bodies are explicitly excluded
    to preserve prompt-cache stability and prevent duplicate context.
    """

    filter_type = "user_corpus_retrieval"
    requires_database = True

    async def apply(
        self,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        user_id: UUID = None,
        config: dict[str, Any] = None,
    ) -> list[ContextPart]:
        canonical_config = resolve_selected_retrieval_config(
            processor=processor,
            config=config,
            canonical_config_key="user_corpus_retrieval_filter",
        )
        settings = resolve_selected_retrieval_settings(
            processor=processor,
            canonical_config=canonical_config,
            canonical_config_key="user_corpus_retrieval_filter",
            legacy_config_key="user_corpus_filter",
            log=logger,
        )
        rag_preset = settings.rag_preset
        top_k = settings.top_k
        max_tokens = settings.max_tokens
        max_chars = settings.max_chars
        if rag_preset == "off" or top_k <= 0 or not user_id:
            return []

        user_message = self._extract_user_message(pipeline_state)
        if not user_message:
            return []

        scope_config = self._resolve_selected_scope_config(
            processor=processor,
            canonical_config=canonical_config,
        )
        target_processor_ids = await self._resolve_target_processor_ids(
            user_id=user_id,
            config=scope_config,
        )
        if not target_processor_ids:
            return []

        try:
            candidates, excluded_ids = await self._load_retrieval_candidates(
                user_id=user_id,
                processor_ids=target_processor_ids,
            )
            if not candidates:
                return []

            # SSOT §2.8/§6: the embed + vector-search waits must run with zero
            # active checkout. Close the read phase and reopen a bounded phase
            # for the locked revalidation read below.
            await release_read_phase(self.db)

            semantic_results = self._dedupe_semantic_results(
                await self._semantic_search_user_scope(
                    query=user_message,
                    user_id=user_id,
                    processor_ids=target_processor_ids,
                    top_k=top_k,
                    exclude_ids=excluded_ids,
                )
            )
            allowed_by_id = await self._revalidate_retrieval_candidates(
                candidates=candidates,
                semantic_results=semantic_results,
                user_id=user_id,
                processor_ids=target_processor_ids,
            )
            filtered_results = [
                allowed_by_id[str(result.get("imprint_id"))][1]
                for result in semantic_results
                if str(result.get("imprint_id")) in allowed_by_id
            ][:top_k]
            if not filtered_results:
                return []

            content = self._format_semantic_results(filtered_results)
            content = self._assemble_content(
                context_parts=[content],
                rag_preset=rag_preset,
                max_tokens=max_tokens,
                max_chars=max_chars,
                truncation="head",
            )
            if not content:
                return []

            route_deadlines = [result["_task_route_valid_until"] for result in filtered_results if result.get("_task_route_valid_until")]
            valid_until = min(route_deadlines, key=datetime.fromisoformat) if route_deadlines else None
            projection_counts = {
                CONTEXT_PROJECTION_INDEX: sum(
                    1
                    for projection, _result in allowed_by_id.values()
                    if projection == CONTEXT_PROJECTION_INDEX
                ),
                CONTEXT_PROJECTION_NONE: sum(
                    1
                    for projection, _result in allowed_by_id.values()
                    if projection == CONTEXT_PROJECTION_NONE
                ),
            }
            result_projection_counts = {
                CONTEXT_PROJECTION_INDEX: sum(
                    1
                    for result in filtered_results
                    if allowed_by_id.get(str(result.get("imprint_id")), (None, {}))[0]
                    == CONTEXT_PROJECTION_INDEX
                ),
                CONTEXT_PROJECTION_NONE: sum(
                    1
                    for result in filtered_results
                    if allowed_by_id.get(str(result.get("imprint_id")), (None, {}))[0]
                    == CONTEXT_PROJECTION_NONE
                ),
            }
            return [
                ContextPart(
                    type="late_context",
                    content=content,
                    metadata={
                        "source_filter": "user_corpus_retrieval_filter",
                        **({"task_route_valid_until": valid_until} if valid_until else {}),
                        "rag_preset": rag_preset,

                        "rag_settings_source": settings.source,
                        "legacy_config_fallback_used": settings.legacy_fallback_used,
                        "query_source": "current_user_input",
                        "processor_count": len(target_processor_ids),
                        "candidate_count": len(candidates),
                        "result_count": len(filtered_results),
                        "projection_counts": projection_counts,
                        "result_projection_counts": result_projection_counts,
                        "stable_content_excluded": True,
                    },
                )
            ]
        except Exception as exc:
            logger.error("UserCorpusRetrievalFilter apply failed: %s", exc, exc_info=True)
            raise


    @staticmethod
    def _resolve_selected_scope_config(
        *,
        processor: ProcessorUnit | Any,
        canonical_config: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge user-corpus scope by key presence, never by truthiness.

        Explicit canonical values, including ``processor_ids=[]``, block the
        corresponding legacy value. Legacy scope is observed only because this
        retrieval filter has already been selected and its ``apply`` is running.
        """

        effective = dict(canonical_config)
        processor_config = getattr(processor, "config", None)
        legacy_config = (
            processor_config.get("user_corpus_filter")
            if isinstance(processor_config, dict)
            else None
        )
        if not isinstance(legacy_config, dict):
            return effective

        fallback_keys = [
            key
            for key in ("processor_ids", "selection_mode", "profile_key")
            if key not in effective and key in legacy_config
        ]
        for key in fallback_keys:
            effective[key] = legacy_config[key]
        if fallback_keys:
            logger.warning(
                "user_corpus_retrieval is using deprecated selected-only user scope "
                "fallback from processor.config.user_corpus_filter for keys=%s; "
                "migrate them to processor.config.user_corpus_retrieval_filter.",
                ",".join(sorted(fallback_keys)),
            )
        return effective

    async def _load_retrieval_candidates(
        self,
        *,
        user_id: UUID,
        processor_ids: list[UUID],
    ) -> tuple[list[Any], set[UUID]]:
        """Load bounded candidate policy without treating summaries as final text."""

        if self.db is None or not hasattr(self.db, "execute"):
            imprints: list[Any] = []
            for processor_id in processor_ids:
                imprints.extend(
                    await crud_corpus.list_imprints(
                        db=self.db,
                        processor_id=processor_id,
                        user_id=user_id,
                    )
                )
        else:
            imprints = await crud_corpus.list_imprint_summaries_for_processors(
                db=self.db,
                user_id=user_id,
                processor_ids=processor_ids,
            )

        deduped: dict[UUID, Any] = {}
        unkeyed: list[Any] = []
        for imprint in imprints:
            imprint_id = getattr(imprint, "imprint_id", None)
            if isinstance(imprint_id, UUID):
                deduped[imprint_id] = imprint
            else:
                unkeyed.append(imprint)
        rows = [*deduped.values(), *unkeyed]

        candidates: list[Any] = []
        excluded_ids: set[UUID] = set()
        for imprint in rows:
            imprint_id = getattr(imprint, "imprint_id", None)
            if not isinstance(imprint_id, UUID):
                continue
            projection = normalize_context_projection(
                getattr(imprint, "context_projection", None),
                is_on=getattr(imprint, "is_on", False),
            )
            is_ready = (
                bool(getattr(imprint, "embed_enabled", False))
                and str(getattr(imprint, "embedding_status", "raw")).strip().lower()
                in _RETRIEVAL_READY_STATUSES
            )
            if projection in _RETRIEVAL_PROJECTIONS and is_ready and not self._is_tag_imprint(imprint):
                candidates.append(imprint)
                continue
            excluded_ids.add(imprint_id)

        logger.debug(
            "UserCorpusRetrievalFilter: processors=%d candidates=%d excluded=%d content_excluded=%s",
            len(processor_ids),
            len(candidates),
            len(excluded_ids),
            any(
                normalize_context_projection(
                    getattr(item, "context_projection", None),
                    is_on=getattr(item, "is_on", False),
                )
                == CONTEXT_PROJECTION_CONTENT
                for item in rows
            ),
        )
        return candidates, excluded_ids

    async def _revalidate_retrieval_candidates(
        self,
        *,
        candidates: list[Any],
        semantic_results: list[dict[str, Any]],
        user_id: UUID,
        processor_ids: list[UUID],
    ) -> dict[str, tuple[str, dict[str, Any]]]:
        """Reapprove candidate ids and rebuild emitted text from durable rows."""

        candidate_ids = {getattr(item, "imprint_id", None) for item in candidates}
        result_ids: list[UUID] = []
        source_results: dict[UUID, dict[str, Any]] = {}
        for result in semantic_results:
            try:
                imprint_id = UUID(str(result.get("imprint_id")))
            except (TypeError, ValueError, AttributeError):
                continue
            if imprint_id not in candidate_ids or imprint_id in source_results:
                continue
            result_ids.append(imprint_id)
            source_results[imprint_id] = result
        if not result_ids:
            return {}

        current_map = await crud_corpus.get_imprints_by_ids_for_processors_scoped(
            db=self.db,
            user_id=user_id,
            processor_ids=processor_ids,
            imprint_ids=result_ids,
            context_lock=True,
        )

        allowed_processors = {str(processor_id) for processor_id in processor_ids}
        allowed_by_id: dict[str, tuple[str, dict[str, Any]]] = {}
        for imprint_id in result_ids:
            current = current_map.get(imprint_id)
            if current is None or self._is_tag_imprint(current):
                continue
            current_processor_id = getattr(current, "processor_id", None)
            if str(current_processor_id) not in allowed_processors:
                continue
            if not self._has_context_body(current):
                continue
            if not is_asset_context_admitted(getattr(current, "imprint_metadata", None)):
                continue
            projection = normalize_context_projection(
                getattr(current, "context_projection", None),
                is_on=getattr(current, "is_on", False),
            )
            if projection not in _RETRIEVAL_PROJECTIONS:
                continue
            if not bool(getattr(current, "embed_enabled", False)):
                continue
            if (
                str(getattr(current, "embedding_status", "raw")).strip().lower()
                not in _RETRIEVAL_READY_STATUSES
            ):
                continue
            rebuilt = self._authoritative_semantic_result(source_results[imprint_id], current)
            receipt = project_task_route(getattr(current, "imprint_metadata", None))
            if receipt and receipt.get("next_review_at"):
                rebuilt["_task_route_valid_until"] = receipt["next_review_at"]
            allowed_by_id[str(imprint_id)] = (projection, rebuilt)
        return allowed_by_id

    async def _semantic_search_user_scope(
        self,
        *,
        query: str,
        user_id: UUID,
        processor_ids: list[UUID],
        top_k: int,
        exclude_ids: set[UUID],
    ) -> list[dict[str, Any]]:
        try:
            from kait_os_main.core.config import Config
            from kait_os_main.core.memory.retrievers.similarity_search import SimilaritySearcher

            if not Config.MEMORY_ENABLED:
                logger.warning("UserCorpusRetrievalFilter: MEMORY_ENABLED=False, skipping semantic search")
                return []

            searcher = SimilaritySearcher(self.db)
            raw_results = await searcher.search_corpus(
                query=query,
                user_id=user_id,
                processor_ids=processor_ids,
                top_k=top_k + len(exclude_ids) + 10,
                use_query_expansion=True,
                include_full_content=False,
            )

            allowed_processors = {str(processor_id) for processor_id in processor_ids}
            filtered: list[dict[str, Any]] = []
            for result in raw_results:
                result_processor_id = result.get("processor_id")
                if result_processor_id is None or str(result_processor_id) not in allowed_processors:
                    continue
                try:
                    imprint_id = UUID(str(result.get("imprint_id")))
                except (TypeError, ValueError, AttributeError):
                    continue
                if imprint_id in exclude_ids:
                    continue
                filtered.append(result)

            filtered.sort(key=lambda item: float(item.get("similarity", 0.0)), reverse=True)
            return filtered[:top_k]
        except Exception as exc:
            logger.error("UserCorpusRetrievalFilter semantic search failed: %s", exc, exc_info=True)
            raise
