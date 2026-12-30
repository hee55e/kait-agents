"""OpenAI provider reasoning helpers (logic-preserving extraction)."""

import logging
from typing import Any

from .reasoning_utils import (
    extract_reasoning_content_texts,
    extract_reasoning_summary_texts,
    join_reasoning_texts,
)

logger = logging.getLogger(__name__)


class OpenAIProviderReasoningMixin:
    def _extract_reasoning_summary(self, reasoning: Any) -> str | None:
        """Extract a textual reasoning summary from OpenAI reasoning payloads."""
        if not reasoning:
            return None

        # OpenAI reasoning models expose summaries, not raw reasoning traces.  Do
        # not concatenate a raw-looking `.text` field here; OpenAI-compatible
        # providers with different exposure semantics (for example xAI Grok) must
        # override this policy in their own provider-local mixin.
        texts: list[str] = []
        texts.extend(extract_reasoning_summary_texts(reasoning))
        texts.extend(extract_reasoning_content_texts(reasoning))

        if texts:
            # 스트리밍 시 단어 경계 유지를 위해 strip 하지 않음
            return join_reasoning_texts(texts)

        if isinstance(reasoning, str):
            # 스트리밍 시 단어 경계 유지를 위해 strip 하지 않음
            return reasoning or None

        return None

    def _build_thinking_event(self, snippet: str | None, emitted: set[str]) -> dict[str, Any] | None:
        """Return an OpenAI reasoning delta as a raw thinking event.

        OpenAI Responses reasoning summary deltas may legitimately repeat common
        words or punctuation (for example ``" the"`` or ``"."``).  This helper
        used to strip and deduplicate snippets, which dropped valid deltas and
        collapsed live thinking text into malformed runs.  Keep the ``emitted``
        parameter for call-site compatibility only; item-level replay suppression
        belongs in the Responses stream owner, not in per-delta text filtering.
        """
        _ = emitted
        if not isinstance(snippet, str) or not snippet:
            return None

        # 공백-만 snippet도 유효한 델타다. xAI(Grok)는 reasoning summary 델타를
        # 단어와 공백을 별도 토큰으로 보내므로, 공백 델타를 버리면 라이브 thinking이
        # "Theusersaid..."처럼 붙어버리고, 이후 도착하는 정본 스냅샷과 텍스트가
        # 달라져 Studio 병합이 실패해 thinking이 두 번 렌더된다.
        # 원본 snippet 반환 (공백 포함): 스트리밍 단어 경계 보존.
        provider_name_resolver = getattr(self, "_native_provider_name", None)
        provider_name = provider_name_resolver() if callable(provider_name_resolver) else "openai"
        return {"type": "thinking", "content": snippet, "provider": provider_name}
