"""Query-sensitive self-corpus retrieval projected beside the current input."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.system_prompt_parts.base.corpus_filter.corpus_filter import (
    CHARS_PER_TOKEN,
    RAG_PRESETS,
    CorpusFilter,
)
from kait_os_main.core.context.filters.system_prompt_parts.base.corpus_filter.corpus_filter_formatting import TaskRouteContextBudget, format_semantic_results
from kait_os_main.core.corpus.asset_contract import is_asset_context_admitted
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

_DEFAULT_RETRIEVAL_PRESET = "medium"
_MAX_RETRIEVAL_TOP_K = 100


@dataclass(frozen=True, slots=True)
class SelectedRetrievalSettings:
    rag_preset: str
    top_k: int
    max_tokens: int
    max_chars: int
    source: str
    legacy_fallback_used: bool


def resolve_selected_retrieval_config(
    *,
    processor: ProcessorUnit | Any,
    config: dict[str, Any] | None,
    canonical_config_key: str,
) -> dict[str, Any]:
    """Return the selected filter's canonical subtree without inventing activation.

    Manifest dispatch passes ``None`` when the canonical subtree is absent and an
    empty dict when it exists but is empty. Direct-call tests may omit dispatch,
    so a missing argument may be recovered from ``processor.config``.
    """

    if isinstance(config, dict):
        return dict(config)
    processor_config = getattr(processor, "config", None)
    if not isinstance(processor_config, dict):
        return {}
    stored = processor_config.get(canonical_config_key)
    return dict(stored) if isinstance(stored, dict) else {}


def _normalize_rag_preset(value: Any, *, default: str) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in RAG_PRESETS else default


def _coerce_runtime_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def resolve_selected_retrieval_settings(
    *,
    processor: ProcessorUnit | Any,
    canonical_config: dict[str, Any],
    canonical_config_key: str,
    legacy_config_key: str,
    log: logging.Logger,
) -> SelectedRetrievalSettings:
    """Resolve tuning only after the retrieval filter was explicitly selected.

    Canonical key presence wins. Only a missing canonical ``rag_preset`` may read
    a legacy stable-filter non-off preset; absent/off/invalid legacy values use
    the new ``medium`` default. Explicit canonical ``off`` is never resurrected.
    """

    canonical_has_preset = "rag_preset" in canonical_config
    legacy_fallback_used = False
    if canonical_has_preset:
        rag_preset = _normalize_rag_preset(
            canonical_config.get("rag_preset"),
            default=_DEFAULT_RETRIEVAL_PRESET,
        )
        source = "canonical"
    else:
        processor_config = getattr(processor, "config", None)
        legacy_config = (
            processor_config.get(legacy_config_key)
            if isinstance(processor_config, dict)
            else None
        )
        legacy_preset = (
            _normalize_rag_preset(legacy_config.get("rag_preset"), default="off")
            if isinstance(legacy_config, dict) and "rag_preset" in legacy_config
            else "off"
        )
        if legacy_preset != "off":
            rag_preset = legacy_preset
            source = "legacy_selected_only"
            legacy_fallback_used = True
            log.warning(
                "%s is selected without canonical rag_preset; using deprecated "
                "processor.config.%s.rag_preset fallback. Migrate tuning to "
                "processor.config.%s.",
                canonical_config_key.removesuffix("_filter"),
                legacy_config_key,
                canonical_config_key,
            )
        else:
            rag_preset = _DEFAULT_RETRIEVAL_PRESET
            source = "default"

    preset_config = RAG_PRESETS[rag_preset]
    top_k = int(preset_config["top_k"])
    max_tokens = int(preset_config["max_tokens"])

    if "top_k" in canonical_config:
        top_k_override = _coerce_runtime_int(canonical_config.get("top_k"))
        if top_k_override is not None and top_k_override > 0:
            top_k = min(top_k_override, _MAX_RETRIEVAL_TOP_K)

    if "max_tokens" in canonical_config:
        max_tokens_override = _coerce_runtime_int(canonical_config.get("max_tokens"))
        if max_tokens_override == -1 or (
            max_tokens_override is not None and max_tokens_override > 0
        ):
            max_tokens = max_tokens_override

    max_chars = max_tokens * CHARS_PER_TOKEN if max_tokens > 0 else -1
    return SelectedRetrievalSettings(
        rag_preset=rag_preset,
        top_k=top_k,
        max_tokens=max_tokens,
        max_chars=max_chars,
        source=source,
        legacy_fallback_used=legacy_fallback_used,
    )


class CorpusRetrievalFilter(CorpusFilter):
    """Return query-specific corpus matches as one ``late_context`` part.

    Stable ``content`` entries are deliberately excluded because CorpusFilter
    already projects those bodies in the system context. Embedded ``index`` and
    ``none`` entries remain eligible for deliberate semantic recall without
    changing their default cognitive placement.
    """

    filter_type = "corpus_retrieval"
    # Production manifest dispatch is database-required; the no-execute
    # compatibility fallback is reachable only through direct test calls.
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
            canonical_config_key="corpus_retrieval_filter",
        )
        settings = resolve_selected_retrieval_settings(
            processor=processor,
            canonical_config=canonical_config,
            canonical_config_key="corpus_retrieval_filter",
            legacy_config_key="corpus_filter",
            log=logger,
        )
        rag_preset = settings.rag_preset
        top_k = settings.top_k
        max_tokens = settings.max_tokens
        max_chars = settings.max_chars
        if rag_preset == "off" or top_k <= 0:
            return []
        if not processor or not getattr(processor, "processor_id", None) or not user_id:
            return []

        user_message = self._extract_user_message(pipeline_state)
        if not user_message:
            return []
        processor_id = processor.processor_id
        try:
            candidates, excluded_ids = await self._load_retrieval_candidates(
                processor_id=processor_id,
                user_id=user_id,
            )
            if not candidates:
                return []

            # SSOT §2.8/§6: the embed + vector-search waits must run with zero
            # active checkout. Close the candidate read phase and reopen a
            # bounded phase for the locked revalidation read below.
            await release_read_phase(self.db)

            semantic_results = self._dedupe_semantic_results(
                await self._semantic_search(
                    query=user_message,
                    user_id=user_id,
                    processor_id=processor_id,
                    top_k=top_k,
                    exclude_ids=excluded_ids,
                )
            )
            allowed_by_id = await self._revalidate_retrieval_candidates(
                candidates=candidates,
                semantic_results=semantic_results,
                processor_id=processor_id,
                user_id=user_id,
            )
            filtered_results = [
                allowed_by_id[str(result.get("imprint_id"))][1]
                for result in semantic_results
                if str(result.get("imprint_id")) in allowed_by_id
            ][:top_k]
            if not filtered_results:
                return []

            task_routes = TaskRouteContextBudget(reference_only=True)
            content = format_semantic_results(filtered_results, logger=logger, task_routes=task_routes)
            content = self._assemble_retrieval_content(
                content=content, task_routes=task_routes, rag_preset=rag_preset,
                max_tokens=max_tokens, max_chars=max_chars,
            )
            if not content:
                return []

            projection_counts = {
                CONTEXT_PROJECTION_INDEX: sum(
                    1 for value, _result in allowed_by_id.values() if value == CONTEXT_PROJECTION_INDEX
                ),
                CONTEXT_PROJECTION_NONE: sum(
                    1 for value, _result in allowed_by_id.values() if value == CONTEXT_PROJECTION_NONE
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
                        **({"task_route_valid_until": task_routes.valid_until} if task_routes.valid_until else {}),
                        "source_filter": "corpus_retrieval_filter",
                        "rag_preset": rag_preset,

                        "rag_settings_source": settings.source,
                        "legacy_config_fallback_used": settings.legacy_fallback_used,
                        "query_source": "current_user_input",
                        "candidate_count": len(candidates),
                        "result_count": len(filtered_results),
                        "projection_counts": projection_counts,
                        "result_projection_counts": result_projection_counts,
                        "stable_content_excluded": True,
                    },
                )
            ]
        except Exception as exc:
            logger.error("CorpusRetrievalFilter apply failed: %s", exc, exc_info=True)
            raise

    def _assemble_retrieval_content(self, *, content: str, task_routes: TaskRouteContextBudget,
                                    rag_preset: str, max_tokens: int, max_chars: int) -> str:
        """Truncate ordinary text only; route receipts and their disclaimer are atomic.

        Retrieval text is ranked, so the budget drops the tail instead of cutting
        the middle out of the top-ranked passage.
        """
        routes = task_routes.render()
        if not routes:
            return self._assemble_content(context_parts=[content], rag_preset=rag_preset,
                                          max_tokens=max_tokens, max_chars=max_chars,
                                          truncation="head")
        ordinary = content[:-len(routes)].rstrip() if content.endswith(routes) else content
        if max_tokens == -1:
            return content
        if max_chars < len(routes):
            # The complete route block cannot fit. Omit it instead of leaving
            # executable-looking defaults without scope/evidence/disclaimer.
            return self._assemble_content(context_parts=[ordinary], rag_preset=rag_preset,
                                          max_tokens=max_tokens, max_chars=max_chars,
                                          truncation="head") if ordinary else ""
        remaining = max_chars - len(routes) - (2 if ordinary else 0)
        ordinary = self._assemble_content(context_parts=[ordinary], rag_preset=rag_preset,
                                         max_tokens=max_tokens, max_chars=remaining,
                                         truncation="head") if remaining > 0 and ordinary else ""
        return "\n\n".join(part for part in (ordinary, routes) if part)

    async def _revalidate_retrieval_candidates(
        self,
        *,
        candidates: list[Any],
        semantic_results: list[dict[str, Any]],
        processor_id: UUID,
        user_id: UUID,
    ) -> dict[str, tuple[str, dict[str, Any]]]:
        """Reapprove ids and rebuild emitted text from current durable rows."""

        candidate_ids = {getattr(item, "imprint_id", None) for item in candidates}
        result_ids: list[UUID] = []
        for result in semantic_results:
            try:
                imprint_id = UUID(str(result.get("imprint_id")))
            except (TypeError, ValueError, AttributeError):
                continue
            if imprint_id in candidate_ids:
                result_ids.append(imprint_id)
        if not result_ids:
            return {}

        if self.db is not None and hasattr(self.db, "execute"):
            current_map = await crud_corpus.get_imprints_by_ids_scoped(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=result_ids,
                context_lock=True,
            )
        else:
            current_rows = await crud_corpus.list_imprints(
                db=self.db,
                processor_id=processor_id,
                user_id=user_id,
            )
            current_map = {
                item.imprint_id: item
                for item in current_rows
                if getattr(item, "imprint_id", None) in result_ids
            }

        allowed_by_id: dict[str, tuple[str, dict[str, Any]]] = {}
        for imprint_id in result_ids:
            current = current_map.get(imprint_id)
            if current is None or self._is_tag_imprint(current):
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
            source_result = next(
                result
                for result in semantic_results
                if str(result.get("imprint_id")) == str(imprint_id)
            )
            allowed_by_id[str(imprint_id)] = (
                projection,
                self._authoritative_semantic_result(source_result, current, include_task_route=True),
            )
        return allowed_by_id

    async def _load_retrieval_candidates(
        self,
        *,
        processor_id: UUID,
        user_id: UUID,
    ) -> tuple[list[Any], set[UUID]]:
        """Load summary-only projection policy and return candidate/exclude sets."""
        if self.db is None or not hasattr(self.db, "execute"):
            imprints = await crud_corpus.list_imprints(
                db=self.db,
                processor_id=processor_id,
                user_id=user_id,
            )
        else:
            imprints = await crud_corpus.list_imprint_summaries(
                db=self.db,
                processor_id=processor_id,
                user_id=user_id,
            )

        candidates: list[Any] = []
        excluded_ids: set[UUID] = set()
        for imprint in imprints:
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
            is_tag = self._is_tag_imprint(imprint)
            if projection in _RETRIEVAL_PROJECTIONS and is_ready and not is_tag:
                candidates.append(imprint)
                continue

            # Exclude stable content plus every non-candidate record so the
            # vector search cannot leak a disallowed projection/status/tag.
            excluded_ids.add(imprint_id)

        logger.debug(
            "CorpusRetrievalFilter: candidates=%d excluded=%d content_excluded=%s",
            len(candidates),
            len(excluded_ids),
            any(
                normalize_context_projection(
                    getattr(item, "context_projection", None),
                    is_on=getattr(item, "is_on", False),
                )
                == CONTEXT_PROJECTION_CONTENT
                for item in imprints
            ),
        )
        return candidates, excluded_ids
