from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import LLM_FACTORY, TOKEN_COUNTER


def get_llm_for_processor(processor: Any, *, db: Any = None) -> Any:
    provider = require_provider(LLM_FACTORY)
    return provider(processor, db=db)


def get_token_counter() -> Any:
    provider = require_provider(TOKEN_COUNTER)
    return provider()
