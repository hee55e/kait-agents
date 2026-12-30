from __future__ import annotations

from typing import Final, Literal

TemplateFamily = Literal[
    "ai_blueprint",
    "ai_profile",
    "context_filter_combo",
    "tool_combo",
    "llm_config",
    "corpus_bundle",
    "trigger",
]

TemplateScope = Literal["system", "custom"]
TemplateStatus = Literal["active", "archived", "deprecated"]

TEMPLATE_FAMILIES: Final[tuple[str, ...]] = (
    "ai_blueprint",
    "ai_profile",
    "context_filter_combo",
    "tool_combo",
    "llm_config",
    "corpus_bundle",
    "trigger",
)

READ_ONLY_PHASE1_FAMILIES: Final[tuple[str, ...]] = TEMPLATE_FAMILIES
RESOLVE_ENABLED_PHASE1_FAMILIES: Final[tuple[str, ...]] = (
    "tool_combo",
    "llm_config",
    "trigger",
)
