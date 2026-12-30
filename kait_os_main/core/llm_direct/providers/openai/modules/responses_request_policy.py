"""Model-specific OpenAI Responses request compatibility policy."""

import logging
from typing import Callable

from ..compatibility import OpenAICompatibility

logger = logging.getLogger(__name__)
_REASONING_UNSUPPORTED_INCLUDE_TOKENS = frozenset({"message.output_text.logprobs"})


def strip_model_unsupported_include_tokens(
    responses_kwargs: dict[str, object],
    *,
    default_model: str,
    normalize_include_tokens: Callable[[object], tuple[list[str], str | list[str] | None]],
) -> None:
    """Remove Responses ``include`` tokens rejected by the selected model."""
    model_name = responses_kwargs.get("model")
    if not isinstance(model_name, str) or not model_name.strip():
        model_name = default_model
    if not OpenAICompatibility.is_gpt6_model(model_name):
        return
    reasoning = responses_kwargs.get("reasoning")
    if (
        OpenAICompatibility.supports_none_effort(model_name)
        and isinstance(reasoning, dict)
        and reasoning.get("effort") == "none"
    ):
        return

    include_tokens, original_include = normalize_include_tokens(responses_kwargs.get("include"))
    filtered_tokens = [token for token in include_tokens if token not in _REASONING_UNSUPPORTED_INCLUDE_TOKENS]
    if len(filtered_tokens) == len(include_tokens):
        return

    removed_tokens = [token for token in include_tokens if token in _REASONING_UNSUPPORTED_INCLUDE_TOKENS]
    logger.warning(
        "[OpenAI] Removed include=%s because this GPT-6 reasoning request does not support output-text logprobs",
        ",".join(removed_tokens),
    )
    if not filtered_tokens:
        responses_kwargs.pop("include", None)
    elif isinstance(original_include, str) and len(filtered_tokens) == 1:
        responses_kwargs["include"] = filtered_tokens[0]
    else:
        responses_kwargs["include"] = filtered_tokens
