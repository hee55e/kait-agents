"""xAI Grok provider reasoning helpers."""

from __future__ import annotations

from typing import Any

from ..openai.modules.reasoning import OpenAIProviderReasoningMixin
from ..openai.modules.reasoning_utils import (
    extract_reasoning_content_texts,
    extract_reasoning_raw_texts,
    extract_reasoning_summary_texts,
    join_reasoning_texts,
)


class GrokProviderReasoningMixin(OpenAIProviderReasoningMixin):
    """Grok-specific reasoning extraction policy over OpenAI-compatible transport.

    xAI exposes Responses reasoning text and reasoning summary streams as distinct
    surfaces.  Prefer raw visible reasoning text when present; fall back to
    summarized reasoning when the model/response only exposes summaries.
    """

    def _extract_reasoning_summary(self, reasoning: Any) -> str | None:
        if not reasoning:
            return None

        raw_text = join_reasoning_texts(extract_reasoning_raw_texts(reasoning))
        if isinstance(raw_text, str) and raw_text:
            if raw_text.strip() == "Thinking...":
                return None
            return raw_text

        texts: list[str] = []
        texts.extend(extract_reasoning_summary_texts(reasoning))
        texts.extend(extract_reasoning_content_texts(reasoning))
        summary = join_reasoning_texts(texts)
        if isinstance(summary, str) and summary.strip() == "Thinking...":
            return None
        if summary:
            return summary

        if isinstance(reasoning, str):
            if reasoning.strip() == "Thinking...":
                return None
            return reasoning or None
        return None

    def _build_thinking_event(self, snippet: str | None, emitted: set[str]) -> dict[str, Any] | None:
        event = super()._build_thinking_event(snippet, emitted)
        if event:
            event["provider"] = "grok"
        return event
