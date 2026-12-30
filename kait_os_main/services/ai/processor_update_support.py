from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.session_compaction_config import promote_token_settings_to_root

logger = logging.getLogger(__name__)


def normalize_llm_config(config: dict[str, Any]) -> dict[str, Any]:
    """Normalize nested legacy llm_provider config into flat provider/model shape."""
    if not config or not isinstance(config, dict):
        return config or {}

    normalized = dict(config)
    llm_provider = config.get("llm_provider")
    if isinstance(llm_provider, dict):
        for key in [
            "provider",
            "model",
            "api_key",
            "api_key_env",
            "base_url",
            "temperature",
            "max_tokens",
            "top_p",
            "top_k",
            "reasoning",
            "context_window",
            "input_token_limit",
            "max_input_tokens",
        ]:
            if key not in normalized or normalized[key] is None:
                if key in llm_provider and llm_provider[key] is not None:
                    normalized[key] = llm_provider[key]

    promote_token_settings_to_root(normalized, overwrite_existing=True)
    normalized.pop("token_settings", None)
    normalized.pop("llm_provider", None)
    logger.info("[ProcessorUpdateSupport] Normalized legacy nested LLM config to canonical FLAT structure")
    return normalized
