from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from kait_os_main.core.common.token_usage_parts.core.media_parts import count_media_parts


def _count_media_parts(content: Any) -> dict[str, int]:
    return count_media_parts(content)


@lru_cache(maxsize=64)
def _make_prompt_token_counter(model_name: str | None):
    from kait_os_main.core.llm_direct.utils.runtime.token_counter import TokenCounter as PromptTokenCounter

    return PromptTokenCounter(model=model_name)


def estimate_content_tokens(content: Any, model_name: str | None = None) -> int:
    """UCF/텍스트 입력의 추정 토큰 수를 반환합니다."""
    try:
        counter = _make_prompt_token_counter(model_name)
    except Exception:
        counter = None

    if counter:
        return int(counter.count_content_payload_tokens(content))

    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, (list, dict)):
        try:
            from kait_os_main.core.common.content import extract_text

            text = extract_text(content)
        except Exception:
            text = ""

    return max(len(text) // 4, 0)


def estimate_tool_definition_tokens(tools: list[dict[str, Any]], model_name: str | None = None) -> int:
    """바인딩 도구 정의(JSON)의 추정 토큰 수를 계산합니다."""
    if not tools:
        return 0

    payload = json.dumps(tools, ensure_ascii=False, sort_keys=True)
    try:
        counter = _make_prompt_token_counter(model_name)
        return int(counter.count_tokens(payload))
    except Exception:
        return max(len(payload) // 4, 0)


__all__ = [
    "estimate_content_tokens",
    "estimate_tool_definition_tokens",
    "_count_media_parts",
]
