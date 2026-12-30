"""Recursion iteration utility helpers."""

from __future__ import annotations

import re
from typing import Any

from kait_os_main.schemas.message import Message

_DELEGATE_PATTERN = re.compile(r"delegate_to\s*\(\s*node_id\s*=\s*['\"]([^'\"]+)['\"]")


def ensure_unique_tool_call_ids(
    messages: list[Message],
    tool_calls: list[dict[str, Any]],
    ai_message: Message,
    llm: Any,
) -> None:
    """LLM provider formatter를 사용해 tool_call_id 중복/형식을 정규화합니다."""
    actual_provider = getattr(llm, "provider", llm)
    formatter = getattr(actual_provider, "formatter", None)
    if not formatter:
        from kait_os_main.core.llm_direct.formatters.openai.formatter import OpenAIMessageFormatter

        formatter = OpenAIMessageFormatter()

    formatter.ensure_unique_tool_call_ids(messages, tool_calls, ai_message)


def detect_delegate_route_node_id(ai_text: str) -> str | None:
    """텍스트 기반 delegate_to(node_id=...) 명령의 node_id를 추출합니다."""
    match = _DELEGATE_PATTERN.search(ai_text)
    if match:
        return match.group(1)
    return None


__all__ = [
    "ensure_unique_tool_call_ids",
    "detect_delegate_route_node_id",
]
