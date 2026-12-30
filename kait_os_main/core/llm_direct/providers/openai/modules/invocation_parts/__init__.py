"""Internal building blocks for OpenAI invocation facade."""

from .execution import (
    run_non_stream_invoke,
    stream_chat_completions,
    stream_responses_api,
)
from .runtime import (
    build_openai_native_tool_event,
    map_openai_native_tool_name,
    prepare_openai_input_token_count_kwargs,
    prepare_openai_request_kwargs,
    resolve_openai_compatible_provider_name,
)

__all__ = [
    "build_openai_native_tool_event",
    "map_openai_native_tool_name",
    "prepare_openai_input_token_count_kwargs",
    "prepare_openai_request_kwargs",
    "resolve_openai_compatible_provider_name",
    "run_non_stream_invoke",
    "stream_chat_completions",
    "stream_responses_api",
]
