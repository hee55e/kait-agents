# 파일명: services/context_filters/corpus_filter.py
"""Stable self-corpus projection for ContextBuilder system context.

This filter owns query-independent corpus scope guidance, ``content`` bodies,
``index`` path hooks, and content-projected graph neighbors. Query-sensitive
semantic retrieval is owned by the separate ``corpus_retrieval`` late-context
filter.
"""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.context.prompt_variables import REFERENCE_SPANS
from kait_os_main.core.context.session_prompt_pins import record_corpus_scope
from kait_os_main.core.corpus.asset_contract import is_asset_context_admitted
from kait_os_main.core.corpus.context_projection import (
    CONTEXT_PROJECTION_INDEX,
    is_context_content_projection,
    is_context_index_visible_projection,
    normalize_context_projection,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    infer_kind_from_imprint_type as kind_from_imprint_type,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    join_kind_path,
    normalize_vfs_path,
    repair_imprint_vfs_metadata_from_structure,
    resolve_vfs_path_from_imprint,
    resolve_vfs_path_from_search_result,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    sanitize_vfs_segment as sanitize_segment,
)
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.text_truncation import truncate_text_head, truncate_text_middle

from .corpus_filter_formatting import (
    TaskRouteContextBudget,
    build_corpus_recall_routes,
    format_core_knowledge,
    format_corpus_recall_router,
    format_corpus_scope_note,
    format_related_knowledge,
    format_semantic_results,
)

logger = logging.getLogger(__name__)

# RAG 프리셋별 설정
RAG_PRESETS = {
    "off": {"max_tokens": -1, "top_k": 0},
    "low": {"max_tokens": 1000, "top_k": 3},
    "medium": {"max_tokens": 3000, "top_k": 5},
    "high": {"max_tokens": 8000, "top_k": 10},
    "unlimited": {"max_tokens": -1, "top_k": 10},
}
CHARS_PER_TOKEN = 4
_SEMANTIC_READY_STATUSES = {"embedded", "mined"}

# Re-chunking a durable body is deterministic but costs ~17ms for a median
# document, and the same bodies are re-read every turn. Bounded LRU keyed by
# body identity so an edited imprint never reuses stale blocks.
_RECHUNK_CACHE: OrderedDict[tuple[str, str, str], dict[str, dict[str, Any]]] = OrderedDict()
_RECHUNK_CACHE_LIMIT = 256


@dataclass(slots=True)
class _ImprintBuckets:
    all_imprints: list[Any]
    active_imprints: list[Any]
    inactive_imprints: list[Any]
    hidden_imprints: list[Any]
    semantic_ready_imprints: list[Any]


class CorpusFilter(BaseContextFilter):
    """Stable self-corpus system-context filter.

    ``content`` entries are loaded, ``index`` entries expose path/name recall
    hooks, and ``none`` remains hidden from the default prompt. Semantic search
    helpers stay on this class for UserCorpusFilter compatibility, but this
    filter's ``apply`` path never performs query-sensitive retrieval.
    """
    filter_type = "corpus"
    # Manifest dispatch must provide an isolated, execute-capable DB session.
    # The no-execute loader branch below is retained only for direct-call test
    # compatibility and is not a production context-dispatch path.
    requires_database = True

    @staticmethod
    def _merge_imprint_views(*collections: list[Any]) -> list[Any]:
        merged: dict[UUID, Any] = {}
        ordered: list[Any] = []
        for collection in collections:
            for imprint in collection:
                imprint_id = getattr(imprint, "imprint_id", None)
                if not isinstance(imprint_id, UUID):
                    continue
                existing = merged.get(imprint_id)
                if existing is None:
                    merged[imprint_id] = imprint
                    ordered.append(imprint)
                    continue
                existing_content = getattr(existing, "content", None)
                new_content = getattr(imprint, "content", None)
                if (not existing_content) and new_content:
                    merged[imprint_id] = imprint
                    index = ordered.index(existing)
                    ordered[index] = imprint
        return ordered

    def __init__(self, db_connection):
        super().__init__(db_connection)

    @staticmethod
    def _is_tag_imprint(imprint: Any) -> bool:
        return str(getattr(imprint, "node_type", "") or "").strip().lower() == "tag"

    @staticmethod
    def _has_context_body(imprint: Any) -> bool:
        return bool(str(getattr(imprint, "content", "") or "").strip())

    @staticmethod
    def _dedupe_semantic_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep the first ranked result for each valid imprint UUID."""
        seen: set[UUID] = set()
        deduped: list[dict[str, Any]] = []
        for result in results:
            try:
                imprint_id = UUID(str(result.get("imprint_id")))
            except (TypeError, ValueError, AttributeError):
                continue
            if imprint_id in seen:
                continue
            seen.add(imprint_id)
            deduped.append(result)
        return deduped

    @staticmethod
    def _recover_matched_chunk(result: dict[str, Any], current: Any) -> dict[str, Any] | None:
        """Return the durable passage the hit matched instead of the whole document.

        Ranking belongs to the derived vector projection, but its indexed body
        does not cross the context boundary. Re-chunking the current durable
        content reproduces ``anchor_id`` deterministically, so the hit can keep
        the passage it actually matched. Without this the matched block (median
        113 chars) is replaced by the entire document (median 3,958 chars) and a
        later context budget cut removes its middle: the exact answer is found
        and then thrown away.

        Returns ``None`` when the anchor cannot be reproduced, which preserves the
        whole-document behaviour for stale indexes.
        """

        anchor_id = str(result.get("anchor_id") or "").strip()
        content = getattr(current, "content", None) or ""
        if not anchor_id or not content.strip():
            return None
        indexed = CorpusFilter._rechunked_blocks(current, content)
        if indexed is None:
            return None
        return indexed.get(anchor_id)

    @staticmethod
    def _rechunked_blocks(current: Any, content: str) -> dict[str, dict[str, Any]] | None:
        """Re-chunk one durable body and index the blocks by ``anchor_id``.

        ``anchor_id`` hashes document name, header path, namespace and local
        index, so the cache key carries the name as well as a digest of the body.
        """

        key = (
            str(getattr(current, "imprint_id", "") or ""),
            str(getattr(current, "name", "") or ""),
            hashlib.sha256(content.encode("utf-8", "ignore")).hexdigest(),
        )
        cached = _RECHUNK_CACHE.get(key)
        if cached is not None:
            _RECHUNK_CACHE.move_to_end(key)
            return cached
        try:
            from kait_os_main.core.memory.embedding.text_generator import TextGenerator

            blocks = TextGenerator().generate_corpus_blocks(current)
        except Exception:  # recovery path only; the caller falls back to the whole body
            logger.debug("CorpusFilter: matched-chunk recovery unavailable", exc_info=True)
            return None
        indexed = {str(block.get("anchor_id") or ""): block for block in blocks}
        _RECHUNK_CACHE[key] = indexed
        while len(_RECHUNK_CACHE) > _RECHUNK_CACHE_LIMIT:
            _RECHUNK_CACHE.popitem(last=False)
        return indexed

    @staticmethod
    def _authoritative_semantic_result(
        result: dict[str, Any],
        current: Any,
        *,
        include_task_route: bool = False,
    ) -> dict[str, Any]:
        """Rebuild injected semantic text from the current durable row.

        Similarity is ranking evidence from the derived vector projection. Every
        identity, path, and body field that crosses the context boundary comes
        from the latest scoped ``NeuralImprint`` instead of the search hit. When
        the hit's ``anchor_id`` is reproducible from that body, the body field is
        the matched passage rather than the whole document.
        """

        matched = CorpusFilter._recover_matched_chunk(result, current)
        header_path: list[str] = []
        matched_text = ""
        if matched:
            matched_text = str(matched.get("raw_text") or "")
            candidate = (matched.get("metadata") or {}).get("header_path")
            if isinstance(candidate, list):
                header_path = [str(item) for item in candidate if str(item).strip()]

        return {
            "imprint_id": str(current.imprint_id),
            "processor_id": str(getattr(current, "processor_id", "") or ""),
            "imprint_type": getattr(current, "imprint_type", None),
            "node_type": getattr(current, "node_type", None),
            "name": getattr(current, "name", None) or "Unknown",
            "path": resolve_vfs_path_from_imprint(current),
            "block_text": matched_text or (getattr(current, "content", None) or ""),
            "similarity": result.get("similarity", 0),
            "header_path": header_path,
            **({"_current_route_row": current} if include_task_route else {}),
        }

    async def apply(
        self,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        user_id: UUID = None,
        config: dict[str, Any] = None,
    ) -> list[ContextPart]:
        """Build query-independent stable corpus context."""
        config = config or {}

        rag_preset = str(config.get("rag_preset", "off") or "off")

        if not processor or not getattr(processor, "processor_id", None):
            return []
        if not user_id:
            logger.warning("CorpusFilter: user_id가 없어 Corpus에 접근할 수 없습니다.")
            return []

        processor_id = processor.processor_id
        try:
            context_parts: list[str] = []
            task_routes = TaskRouteContextBudget()
            all_imprint_ids: set[UUID] = set()
            buckets = await self._load_imprint_buckets(processor_id=processor_id, user_id=user_id)
            record_corpus_scope(buckets)

            reference_spans: list[tuple[int, int]] = []
            self._append_index_sections(context_parts=context_parts, all_imprint_ids=all_imprint_ids, buckets=buckets, task_routes=task_routes, reference_spans=reference_spans)

            if buckets.active_imprints:
                await self._append_related_section(
                    context_parts=context_parts,
                    active_imprints=buckets.active_imprints,
                    user_id=user_id,
                    processor_ids=[processor_id],
                    task_routes=task_routes,
                )

            route_content = task_routes.render()
            if route_content:
                context_parts.append(route_content)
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
            index_route_count = len(index_routes)
            index_rendered_count = sum(len(row["entries"]) for row in index_routes)
            index_omitted_count = max(0, len(buckets.inactive_imprints) - index_rendered_count)
            return [
                ContextPart(
                    type="system_prompt",
                    content=content,
                    metadata={
                        **({"task_route_valid_until": task_routes.valid_until} if task_routes.valid_until else {}),
                        "source_filter": "corpus_filter",
                        **({REFERENCE_SPANS: reference_spans} if reference_spans else {}),
                        "projection_mode": "stable",
                        "stable_projection_version": "corpus-stable-filter-v5",
                        "rag_preset": rag_preset,
                        "active_count": len(buckets.active_imprints),
                        "inactive_count": len(buckets.inactive_imprints),
                        "hidden_count": len(buckets.hidden_imprints),
                        "semantic_ready_count": len(buckets.semantic_ready_imprints),
                        "content_body_count": content_body_count,
                        "empty_content_count": len(buckets.active_imprints) - content_body_count,
                        "index_route_count": index_route_count,
                        "index_entry_count": len(buckets.inactive_imprints),
                        "index_rendered_count": index_rendered_count,
                        "index_omitted_count": index_omitted_count,
                        "index_router_complete": index_omitted_count == 0,
                        "index_router_entry_limit": 500,
                        "stable_context_chars": len(content),
                        "projection_counts": {
                            "content": len(buckets.active_imprints),
                            "index": len(buckets.inactive_imprints),
                            "none": len(buckets.hidden_imprints),
                        },
                    },
                )
            ]
        except Exception as e:
            logger.error("Corpus Filter 적용 중 오류: %s", e, exc_info=True)
            raise

    def _resolve_rag_settings(self, config: dict[str, Any]) -> tuple[str, int, int, int]:
        from kait_os_main.core.config import Config

        rag_preset = config.get("rag_preset", "off")
        preset_config = RAG_PRESETS.get(rag_preset, RAG_PRESETS["off"])
        max_tokens = int(preset_config["max_tokens"])
        top_k = int(preset_config["top_k"])
        max_chars = max_tokens * CHARS_PER_TOKEN

        logger.debug(
            "[CorpusFilter] RAG 설정: rag_preset='%s' -> max_tokens=%s, top_k=%s, MEMORY_ENABLED=%s",
            rag_preset,
            max_tokens,
            top_k,
            Config.MEMORY_ENABLED,
        )
        return rag_preset, top_k, max_tokens, max_chars

    async def _load_imprint_buckets(self, *, processor_id: UUID, user_id: UUID) -> _ImprintBuckets:
        if self.db is None or not hasattr(self.db, "execute"):
            raw_imprints = await crud_corpus.list_imprints(db=self.db, processor_id=processor_id, user_id=user_id)
            # Direct no-database compatibility calls have no graph source. This
            # is an explicit unavailable-feature branch, not an execution error.
            edges = []
            repair_imprint_vfs_metadata_from_structure(raw_imprints, edges)
            raw_visible_imprints = [
                item
                for item in raw_imprints
                if not self._is_tag_imprint(item)
                and is_asset_context_admitted(getattr(item, "imprint_metadata", None))
            ]
            active_imprints = [item for item in raw_visible_imprints if is_context_content_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False))]
            inactive_imprints = [item for item in raw_visible_imprints if normalize_context_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False)) == CONTEXT_PROJECTION_INDEX]
            hidden_imprints = [item for item in raw_visible_imprints if not is_context_index_visible_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False))]
            all_imprints = [item for item in raw_visible_imprints if is_context_index_visible_projection(getattr(item, "context_projection", None), is_on=getattr(item, "is_on", False))]
            semantic_ready_imprints = [
                item
                for item in active_imprints
                if bool(getattr(item, "embed_enabled", False))
                and str(getattr(item, "embedding_status", "raw")).strip().lower() in _SEMANTIC_READY_STATUSES
            ]
            return _ImprintBuckets(
                all_imprints=all_imprints,
                active_imprints=active_imprints,
                inactive_imprints=inactive_imprints,
                hidden_imprints=hidden_imprints,
                semantic_ready_imprints=semantic_ready_imprints,
            )

        imprint_summaries = await crud_corpus.list_context_imprint_summaries(
            db=self.db,
            processor_id=processor_id,
            user_id=user_id,
            context_lock=True,
        )
        if not imprint_summaries:
            return _ImprintBuckets(
                all_imprints=[],
                active_imprints=[],
                inactive_imprints=[],
                hidden_imprints=[],
                semantic_ready_imprints=[],
            )
        edges = await crud_corpus.get_edges_by_processor_scoped(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        repair_imprint_vfs_metadata_from_structure(imprint_summaries, edges)

        current_visible_imprints = [
            item
            for item in imprint_summaries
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
            in _SEMANTIC_READY_STATUSES
        ]
        merged_imprints = self._merge_imprint_views(active_imprints, inactive_imprints)

        logger.debug(
            "CorpusFilter: total=%d, content=%d, index=%d, hidden=%d, semantic_ready=%d",
            len(merged_imprints),
            len(active_imprints),
            len(inactive_imprints),
            len(hidden_imprints),
            len(semantic_ready_imprints),
        )
        return _ImprintBuckets(
            all_imprints=merged_imprints,
            active_imprints=active_imprints,
            inactive_imprints=inactive_imprints,
            hidden_imprints=hidden_imprints,
            semantic_ready_imprints=semantic_ready_imprints,
        )

    def _append_index_sections(
        self,
        *,
        context_parts: list[str],
        all_imprint_ids: set[UUID],
        buckets: _ImprintBuckets,
        task_routes: TaskRouteContextBudget | None = None,
        reference_spans: list[tuple[int, int]] | None = None,
    ) -> None:
        active_imprints = buckets.active_imprints
        if buckets.all_imprints or buckets.hidden_imprints:
            scope_sentence = None
            persistence_sentence = None
            index_read_guidance = None
            if getattr(self, "filter_type", "corpus") == "user_corpus":
                scope_sentence = (
                    "This corpus context is assembled from selected user-level corpus processors "
                    "configured for this filter; it is a user baseline, not the current self's private corpus."
                )
                persistence_sentence = (
                    "When an important user-level baseline should persist beyond this session, "
                    "consider whether it belongs in the appropriate user corpus; self-specific neural traces belong in the current processor's own corpus."
                )
                index_read_guidance = (
                    "These paths may belong to different processors; do not assume the self-scoped Corpus Tool can open them. "
                    "Use selected User Corpus retrieval when available, or an explicitly authorized processor-scoped management surface."
                )
            context_parts.append(
                format_corpus_scope_note(
                    content_count=len(buckets.active_imprints),
                    index_count=len(buckets.inactive_imprints),
                    none_count=len(buckets.hidden_imprints),
                    scope_sentence=scope_sentence,
                    persistence_sentence=persistence_sentence,
                    index_read_guidance=index_read_guidance,
                )
            )

        if active_imprints:
            for imprint in active_imprints[:3]:
                logger.debug("  - 상시로드: %s (content length: %d)", imprint.name, len(imprint.content or ""))

            body_spans: list[tuple[int, int]] | None = [] if reference_spans is not None else None
            if task_routes is not None or body_spans is not None:
                core_content = format_core_knowledge(active_imprints, task_routes=task_routes, reference_spans=body_spans)
            else:
                core_content = self._format_core_knowledge(active_imprints)
            if core_content:
                if reference_spans is not None and body_spans:
                    offset = sum(len(section) + 2 for section in context_parts)
                    reference_spans.extend((offset + start, offset + end) for start, end in body_spans)
                context_parts.append(core_content)
            all_imprint_ids.update(item.imprint_id for item in active_imprints)

        if buckets.inactive_imprints:
            recall_router = format_corpus_recall_router(buckets.inactive_imprints, limit=500)
            if recall_router:
                context_parts.append(recall_router)

    async def _append_semantic_section(
        self,
        *,
        context_parts: list[str],
        all_imprint_ids: set[UUID],
        buckets: _ImprintBuckets,
        user_message: str | None,
        user_id: UUID,
        processor_id: UUID,
        top_k: int,
    ) -> None:
        has_any_imprints = bool(buckets.all_imprints)
        has_semantic_ready_imprints = bool(buckets.semantic_ready_imprints)

        if user_message and top_k > 0 and has_semantic_ready_imprints:
            semantic_results = await self._semantic_search(
                query=user_message,
                user_id=user_id,
                processor_id=processor_id,
                top_k=top_k,
                exclude_ids=all_imprint_ids,
            )
            if semantic_results:
                allowed_semantic_ids = {str(item.imprint_id) for item in buckets.semantic_ready_imprints}
                semantic_results = [
                    result
                    for result in semantic_results
                    if str(result.get("imprint_id")) in allowed_semantic_ids
                ][:top_k]
            if semantic_results:
                for index, result in enumerate(semantic_results[:3]):
                    header_path = result.get("header_path", [])
                    similarity = result.get("similarity", 0)
                    block_preview = (result.get("block_text") or result.get("snippet", ""))[:100]
                    logger.debug(
                        "CorpusFilter: Result #%d: similarity=%.3f, name=%s, headers=%s, preview='%s...'",
                        index + 1,
                        similarity,
                        result.get("name"),
                        header_path,
                        block_preview,
                    )

                semantic_content = self._format_semantic_results(semantic_results)
                if semantic_content:
                    context_parts.append(semantic_content)

            all_imprint_ids.update(result["imprint_id"] for result in semantic_results if result.get("imprint_id"))
            logger.debug("CorpusFilter: %d개 유사도 검색 결과", len(semantic_results))
            return

        if user_message and top_k > 0 and not has_any_imprints:
            logger.debug("CorpusFilter: No imprints for processor, skipping semantic search warm-up")
            return
        if user_message and top_k > 0 and not has_semantic_ready_imprints:
            logger.debug(
                "CorpusFilter: Skipping semantic search because no embed-ready imprints "
                "(embed_enabled=true and embedding_status in embedded|mined)"
            )
            return
        if top_k <= 0:
            logger.debug("CorpusFilter: semantic search disabled by rag_preset")

    async def _append_related_section(
        self,
        *,
        context_parts: list[str],
        active_imprints: list[Any],
        user_id: UUID,
        processor_ids: list[UUID],
        task_routes: TaskRouteContextBudget | None = None,
    ) -> None:
        merged_nodes: dict[UUID, Any] = {}
        merged_edges: dict[Any, Any] = {}
        allow_missing_processor_id = len(processor_ids) == 1
        for processor_id in processor_ids:
            processor_seed_ids = [
                item.imprint_id
                for item in active_imprints
                if getattr(item, "processor_id", None) == processor_id
                or (allow_missing_processor_id and getattr(item, "processor_id", None) is None)
            ]
            if not processor_seed_ids:
                continue
            scoped_graph = await crud_corpus.get_subgraph_scoped(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
                seed_ids=processor_seed_ids,
                depth=1,
            )
            graph_nodes = scoped_graph.get("nodes", [])
            graph_node_ids = [
                node.imprint_id
                for node in graph_nodes
                if isinstance(getattr(node, "imprint_id", None), UUID)
            ]
            if self.db is not None and hasattr(self.db, "execute"):
                current_map = await crud_corpus.get_imprints_by_ids_scoped(
                    db=self.db,
                    user_id=user_id,
                    processor_id=processor_id,
                    imprint_ids=graph_node_ids,
                    context_lock=True,
                )
            else:
                current_map = {
                    node.imprint_id: node
                    for node in graph_nodes
                    if isinstance(getattr(node, "imprint_id", None), UUID)
                }

            # A projection may repeat an id previously merged from another graph
            # view. Evict it before re-admission so a now-missing or blocked locked
            # row cannot survive from stale merge state.
            for imprint_id in graph_node_ids:
                merged_nodes.pop(imprint_id, None)

            processor_admitted_ids: set[UUID] = set()
            for imprint_id in graph_node_ids:
                node = current_map.get(imprint_id)
                if node is None or self._is_tag_imprint(node):
                    continue
                if not is_asset_context_admitted(getattr(node, "imprint_metadata", None)):
                    continue
                if not is_context_content_projection(
                    getattr(node, "context_projection", None),
                    is_on=getattr(node, "is_on", False),
                ):
                    continue
                merged_nodes[imprint_id] = node
                processor_admitted_ids.add(imprint_id)

            for edge in scoped_graph.get("edges", []):
                if (
                    getattr(edge, "source_id", None) not in processor_admitted_ids
                    or getattr(edge, "target_id", None) not in processor_admitted_ids
                ):
                    continue
                edge_key = getattr(edge, "edge_id", None) or (
                    getattr(edge, "source_id", None),
                    getattr(edge, "target_id", None),
                    getattr(edge, "relation_type", None),
                )
                merged_edges[edge_key] = edge

        admitted_node_ids = set(merged_nodes)
        subgraph = {
            "nodes": list(merged_nodes.values()),
            "edges": [
                edge
                for edge in merged_edges.values()
                if getattr(edge, "source_id", None) in admitted_node_ids
                and getattr(edge, "target_id", None) in admitted_node_ids
            ],
        }
        repair_imprint_vfs_metadata_from_structure(subgraph["nodes"], subgraph["edges"])
        related_content = format_related_knowledge(active_imprints, subgraph, task_routes=task_routes) if task_routes is not None else self._format_related_knowledge(active_imprints, subgraph)
        if related_content:
            context_parts.append(related_content)

    def _assemble_content(self, *, context_parts: list[str], rag_preset: str, max_tokens: int, max_chars: int,
                          truncation: str = "middle") -> str:
        content = "\n\n".join(context_parts)
        if not content:
            return ""

        if max_chars > 0 and len(content) > max_chars:
            logger.debug("CorpusFilter: '%s' 프리셋으로 %d 토큰 (%d chars) 제한 적용", rag_preset, max_tokens, max_chars)
            if truncation == "head":
                # Retrieval results are ranked: keep the top passages whole and
                # drop the tail instead of deleting the middle of the best hit.
                return truncate_text_head(content, max_chars=max_chars)
            return truncate_text_middle(content, max_chars=max_chars)

        if max_chars <= 0:
            logger.debug("CorpusFilter: '%s' 프리셋 적용 (토큰 제한 없음)", rag_preset)
        return content

    def _extract_user_message(self, pipeline_state: dict[str, Any]) -> str | None:
        """pipeline_state에서 사용자 메시지를 추출합니다."""
        if not pipeline_state:
            logger.debug("CorpusFilter: pipeline_state is None")
            return None

        original_input = pipeline_state.get("original_user_input")
        if original_input:
            if isinstance(original_input, str):
                logger.debug("CorpusFilter: Found original_user_input (str): %s...", original_input[:50])
                return original_input
            if isinstance(original_input, dict):
                text = original_input.get("text") or original_input.get("content", "")
                if text:
                    logger.debug("CorpusFilter: Found original_user_input (dict): %s...", text[:50])
                    return text
            if isinstance(original_input, list):
                text_parts: list[str] = []
                for part in original_input:
                    if isinstance(part, dict) and part.get("type") == "text":
                        text_parts.append(part.get("text", ""))
                    elif isinstance(part, str):
                        text_parts.append(part)
                if text_parts:
                    text = " ".join(text_parts)
                    logger.debug("CorpusFilter: Found original_user_input (list): %s...", text[:50])
                    return text

        current_input = pipeline_state.get("current_input")
        if current_input and isinstance(current_input, str):
            logger.debug("CorpusFilter: Found current_input: %s...", current_input[:50])
            return current_input

        if "user_message" in pipeline_state:
            msg = pipeline_state["user_message"]
            if isinstance(msg, str):
                logger.debug("CorpusFilter: Found user_message (str): %s...", msg[:50])
                return msg
            if isinstance(msg, dict):
                text = msg.get("content") or msg.get("text")
                if text:
                    logger.debug("CorpusFilter: Found user_message (dict): %s...", text[:50])
                    return text

        messages = pipeline_state.get("messages", [])
        for msg in reversed(messages):
            if not isinstance(msg, dict) or msg.get("role") != "user":
                continue
            content = msg.get("content")
            if isinstance(content, str):
                logger.debug("CorpusFilter: Found in messages array: %s...", content[:50])
                return content
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text = block.get("text")
                        if text:
                            logger.debug("CorpusFilter: Found in messages (multimodal): %s...", text[:50])
                            return text

        if "input_text" in pipeline_state:
            text = pipeline_state["input_text"]
            logger.debug("CorpusFilter: Found input_text: %s...", str(text)[:50])
            return text

        logger.warning("CorpusFilter: No user message found. pipeline_state keys: %s", list(pipeline_state.keys())[:10])
        return None

    async def _semantic_search(
        self,
        query: str,
        user_id: UUID,
        processor_id: UUID,
        top_k: int,
        exclude_ids: set[UUID],
    ) -> list[dict[str, Any]]:
        """ChromaDB에서 유사도 검색을 수행합니다."""
        try:
            from kait_os_main.core.config import Config
            from kait_os_main.core.memory.retrievers.similarity_search import SimilaritySearcher

            logger.info(
                "CorpusFilter: Semantic search starting - query='%s...', top_k=%s, MEMORY_ENABLED=%s",
                query[:50],
                top_k,
                Config.MEMORY_ENABLED,
            )

            if not Config.MEMORY_ENABLED:
                logger.warning("CorpusFilter: MEMORY_ENABLED=False, skipping semantic search")
                return []

            searcher = SimilaritySearcher(self.db)
            results = await searcher.search_corpus(
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                top_k=top_k + len(exclude_ids),
                use_query_expansion=True,
                include_full_content=False,
            )
            logger.info("CorpusFilter: ChromaDB returned %d results", len(results))

            filtered: list[dict[str, Any]] = []
            for result in results:
                imprint_id = result.get("imprint_id")
                if not imprint_id:
                    continue
                try:
                    iid = imprint_id if isinstance(imprint_id, UUID) else UUID(str(imprint_id))
                    if iid not in exclude_ids:
                        filtered.append(result)
                except (ValueError, TypeError):
                    filtered.append(result)

            logger.info("CorpusFilter: After filtering, %d results remain", len(filtered))
            return filtered[:top_k]

        except Exception as e:
            logger.error("CorpusFilter: Semantic search 실패: %s", e, exc_info=True)
            raise

    # ---------------------------------------------------------------------
    # Formatting/VFS wrappers (backward-compatible method surface)
    # ---------------------------------------------------------------------
    def _format_semantic_results(self, results: list[dict[str, Any]]) -> str:
        return format_semantic_results(
            results, logger=logger,
            task_routes=TaskRouteContextBudget(reference_only=True) if self.filter_type == "corpus_retrieval" else None,
        )

    def _format_core_knowledge(self, active_imprints: list[Any]) -> str:
        return format_core_knowledge(active_imprints)

    def _format_disabled_corpus_index(self, inactive_imprints: list[Any], limit: int = 500) -> str:
        """Compatibility wrapper for the compact exact-path recall router."""
        return format_corpus_recall_router(inactive_imprints, limit=limit)

    def _format_related_knowledge(self, active_imprints: list[Any], subgraph: dict[str, Any]) -> str:
        return format_related_knowledge(active_imprints, subgraph)

    def _kind_from_imprint_type(self, imprint_type: str | None) -> str:
        return kind_from_imprint_type(imprint_type)

    def _sanitize_segment(self, value: Any) -> str:
        return sanitize_segment(value)

    def _normalize_vfs_path(self, path: Any) -> str:
        return normalize_vfs_path(path)

    def _join_kind_path(self, kind: str, folder: Any, name: Any) -> str:
        return join_kind_path(kind, folder, name)

    def _resolve_vfs_path_from_imprint(self, imprint: Any) -> str:
        return resolve_vfs_path_from_imprint(imprint)

    def _resolve_vfs_path_from_search_result(self, result: dict[str, Any]) -> str:
        return resolve_vfs_path_from_search_result(result)
