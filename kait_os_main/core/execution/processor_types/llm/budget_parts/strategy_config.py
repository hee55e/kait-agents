"""History trim strategy configuration resolver."""

from __future__ import annotations

import os
from typing import Any

_ENV_KEY = "EXECUTOR_HISTORY_TRIM_STRATEGIES"
_DEFAULT_STRATEGIES: tuple[str, ...] = ("segment_priority", "turn_block")
_ALLOWED_STRATEGIES: set[str] = {"segment_priority", "turn_block"}


def resolve_history_trim_strategies(processor_config: dict[str, Any] | None) -> tuple[str, ...]:
    """
    Resolve ordered history trim strategies from env/config.

    Priority:
    1) ENV `EXECUTOR_HISTORY_TRIM_STRATEGIES`
    2) token_settings.history_trim_strategies / history_trim_strategy
    3) root/llm_provider fallback keys
    4) default
    """
    raw = _resolve_raw_value(processor_config)
    parsed = _parse_strategies(raw)
    return parsed or _DEFAULT_STRATEGIES


def _resolve_raw_value(processor_config: dict[str, Any] | None) -> Any:
    env_raw = os.getenv(_ENV_KEY)
    if isinstance(env_raw, str) and env_raw.strip():
        return env_raw

    cfg = processor_config if isinstance(processor_config, dict) else {}
    llm_provider = cfg.get("llm_provider")
    llm_provider = llm_provider if isinstance(llm_provider, dict) else {}
    token_settings = cfg.get("token_settings")
    if not isinstance(token_settings, dict):
        nested_token_settings = llm_provider.get("token_settings")
        token_settings = nested_token_settings if isinstance(nested_token_settings, dict) else {}

    for source in (token_settings, cfg, llm_provider):
        for key in ("history_trim_strategies", "history_trim_strategy"):
            value = source.get(key)
            if value is not None:
                return value
    return None


def _parse_strategies(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()

    candidates: list[str] = []
    if isinstance(raw, str):
        candidates = [chunk.strip().lower() for chunk in raw.split(",") if chunk.strip()]
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if item is None:
                continue
            text = str(item).strip().lower()
            if text:
                candidates.append(text)
    else:
        text = str(raw).strip().lower()
        if text:
            candidates = [text]

    resolved: list[str] = []
    seen: set[str] = set()
    for name in candidates:
        if name not in _ALLOWED_STRATEGIES:
            continue
        if name in seen:
            continue
        seen.add(name)
        resolved.append(name)

    return tuple(resolved)
