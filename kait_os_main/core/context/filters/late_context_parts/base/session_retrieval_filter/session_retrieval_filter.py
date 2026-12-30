"""Query-sensitive cross-session recall projected beside the current input.

This is the session counterpart of ``CorpusRetrievalFilter``. The corpus filter
recalls durable knowledge; this one recalls *conversation* — the turns of every
session this user has had, not just the live one. That cross-session sweep is
the whole point, so no ``session_id`` restriction is applied to the search.

Selection, preset resolution, override handling and truncation are shared with
the corpus lane instead of reimplemented, so both lanes stay one pattern.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.late_context_parts.base.corpus_retrieval_filter.corpus_retrieval_filter import (
    SelectedRetrievalSettings,
    resolve_selected_retrieval_config,
    resolve_selected_retrieval_settings,
)
from kait_os_main.core.context.filters.system_prompt_parts.base.corpus_filter.corpus_filter import (
    CorpusFilter,
)
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)

_CANONICAL_CONFIG_KEY = "session_retrieval_filter"

# No legacy session lane ever existed, so the compatibility fallback must never
# fire. Passing a key that cannot appear in a processor config makes the shared
# resolver fall through to its documented ``medium`` default instead of
# resurrecting tuning from some unrelated subtree.
_ABSENT_LEGACY_CONFIG_KEY = "__no_legacy_session_retrieval_lane__"

# Overfetch factor used when the live session is excluded, so that dropping its
# hits does not silently shrink the result set below ``top_k``.
_EXCLUSION_OVERFETCH_FACTOR = 3
_MAX_EXCLUSION_OVERFETCH = 300


def _extract_result_text(result: dict[str, Any]) -> str:
    """Flatten a session-search row's ``content`` blocks into plain text."""

    content = result.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        texts: list[str] = []
        for block in content:
            if isinstance(block, str):
                texts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    texts.append(text)
        return "\n".join(texts).strip()
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return text.strip()
    return ""


def _format_session_results(results: list[dict[str, Any]]) -> str:
    """Render recalled turns as one readable, source-attributed block."""

    sections: list[str] = []
    for result in results:
        text = _extract_result_text(result)
        if not text:
            continue
        session_id = str(result.get("session_id") or "")
        timestamp = str(result.get("timestamp") or "")
        score = result.get("score")
        metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
        sender_types = metadata.get("sender_types")
        header_bits = [f"session={session_id[:8]}"] if session_id else []
        if timestamp:
            header_bits.append(timestamp)
        if isinstance(sender_types, list) and sender_types:
            header_bits.append("/".join(str(item) for item in sender_types))
        if isinstance(score, (int, float)):
            header_bits.append(f"score={float(score):.3f}")
        header = f"[{' | '.join(header_bits)}]" if header_bits else ""
        sections.append(f"{header}\n{text}".strip())
    return "\n\n".join(sections)


class SessionRetrievalFilter(CorpusFilter):
    """Return query-relevant past conversation turns as one ``late_context`` part.

    The lane is cross-session by default because chat history already carries the
    live session; re-injecting it would duplicate context and let the current
    conversation crowd out genuinely older recall.
    """

    filter_type = "session_retrieval"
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
            canonical_config_key=_CANONICAL_CONFIG_KEY,
        )
        settings: SelectedRetrievalSettings = resolve_selected_retrieval_settings(
            processor=processor,
            canonical_config=canonical_config,
            canonical_config_key=_CANONICAL_CONFIG_KEY,
            legacy_config_key=_ABSENT_LEGACY_CONFIG_KEY,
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

        exclude_current_session = bool(canonical_config.get("exclude_current_session", True))
        current_session_id = pipeline_state.get("session_id")
        current_session_id = str(current_session_id) if current_session_id else None

        fetch_top_k = top_k
        if exclude_current_session and current_session_id:
            fetch_top_k = min(top_k * _EXCLUSION_OVERFETCH_FACTOR, _MAX_EXCLUSION_OVERFETCH)

        try:
            provider = self._build_provider()
            if provider is None:
                return []

            candidates = await provider.search_session_history(
                query=user_message,
                user_id=user_id,
                top_k=fetch_top_k,
            )
            if not candidates:
                return []

            current_session_result_count = 0
            filtered_results: list[dict[str, Any]] = []
            for result in candidates:
                if not isinstance(result, dict):
                    continue
                if exclude_current_session and current_session_id:
                    if str(result.get("session_id") or "") == current_session_id:
                        current_session_result_count += 1
                        continue
                filtered_results.append(result)
                if len(filtered_results) >= top_k:
                    break

            if not filtered_results:
                return []

            content = _format_session_results(filtered_results)
            if not content:
                return []
            content = self._assemble_content(
                context_parts=[content],
                rag_preset=rag_preset,
                max_tokens=max_tokens,
                max_chars=max_chars,
            )
            if not content:
                return []

            distinct_sessions = {
                str(result.get("session_id"))
                for result in filtered_results
                if result.get("session_id")
            }
            return [
                ContextPart(
                    type="late_context",
                    content=content,
                    metadata={
                        "source_filter": "session_retrieval_filter",
                        "rag_preset": rag_preset,
                        "rag_settings_source": settings.source,
                        "legacy_config_fallback_used": settings.legacy_fallback_used,
                        "query_source": "current_user_input",
                        "search_surface": (
                            "turn_documents"
                            if getattr(provider, "use_turn_search_documents", False)
                            else "legacy_chat_messages"
                        ),
                        "scope": "cross_session",
                        "candidate_count": len(candidates),
                        "result_count": len(filtered_results),
                        "distinct_session_count": len(distinct_sessions),
                        "current_session_id": current_session_id,
                        "current_session_excluded": bool(
                            exclude_current_session and current_session_id
                        ),
                        "current_session_result_count": current_session_result_count,
                        "top_k": top_k,
                        "max_chars": max_chars,
                    },
                )
            ]
        except Exception as exc:
            logger.error("SessionRetrievalFilter apply failed: %s", exc, exc_info=True)
            raise

    def _build_provider(self):
        """Build the session-search owner, or ``None`` when no session is bound."""

        from kait_os_main.core.rag_direct.providers.postgres_fts.provider import (
            PostgresFTSProvider,
        )

        if self.db is None or not hasattr(self.db, "execute"):
            logger.debug("SessionRetrievalFilter: no database session bound; skipping")
            return None
        return PostgresFTSProvider(self.db)
