from __future__ import annotations

from typing import Any, Literal, TypeAlias

_IMAGE_TOKEN_COST = 512
_VIDEO_TOKEN_COST = 768
_AUDIO_TOKEN_COST = 512

_USAGE_ALIASES: dict[str, tuple[str, ...]] = {
    "input_tokens": (
        "input_tokens",
        "prompt_tokens",
        "prompt_token_count",
        "promptTokenCount",
        "input_token_count",
    ),
    "output_tokens": (
        "output_tokens",
        "completion_tokens",
        "candidates_token_count",
        "candidatesTokenCount",
        "output_token_count",
    ),
    "total_tokens": (
        "total_tokens",
        "total_token_count",
        "totalTokenCount",
    ),
    "cached_tokens": (
        "cached_tokens",
        "cache_read_input_tokens",
        "cached_content_token_count",
        "cachedContentTokenCount",
    ),
    # Audio understanding bills audio input at its own rate, so the provider
    # reports the audio share separately in ``input_tokens_details``. Without an
    # alias here the whitelist normalization dropped the bucket and no consumer
    # could price the audio portion apart from text.
    "audio_tokens": (
        "audio_tokens",
        "prompt_audio_tokens",
    ),
    "cache_creation_tokens": (
        "cache_creation_tokens",
        "cache_creation_input_tokens",
        "cache_write_tokens",
    ),
    "reasoning_tokens": (
        "reasoning_tokens",
        "thinking_tokens",
        "thoughts_tokens",
        "thoughts_token_count",
        "thoughtsTokenCount",
    ),
    "tool_use_prompt_tokens": (
        "tool_use_prompt_tokens",
        "tool_use_prompt_token_count",
        "toolUsePromptTokenCount",
    ),
}

UsageLike: TypeAlias = dict[str, Any]
TokenGridScope: TypeAlias = Literal["turn", "iteration"]

TOKEN_GRID_SCOPES: frozenset[TokenGridScope] = frozenset(("turn", "iteration"))

__all__ = [
    "_IMAGE_TOKEN_COST",
    "_VIDEO_TOKEN_COST",
    "_AUDIO_TOKEN_COST",
    "_USAGE_ALIASES",
    "UsageLike",
    "TokenGridScope",
    "TOKEN_GRID_SCOPES",
]
