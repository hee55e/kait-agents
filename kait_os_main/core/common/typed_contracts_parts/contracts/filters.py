from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class FilterContextParams(TypedDict, total=False):
    """Parameters passed to context filters."""

    # Identity
    user_id: str
    session_id: str
    ai_instance_id: str
    processor_id: NotRequired[str]

    # Input
    user_input: str
    attachments: NotRequired[list[Any]]
    parsed_attachments: NotRequired[list[dict[str, Any]]]

    # State
    db: Any  # AsyncSession
    conversation_id: NotRequired[str]
    world_session_id: NotRequired[str]

    # Configuration
    perception_config: NotRequired[dict[str, Any]]
    filter_params: NotRequired[dict[str, Any]]


class PerceptionConfig(TypedDict, total=False):
    """Perception pipeline configuration (from ProcessorUnit)."""

    history_depth: NotRequired[int]  # Number of messages to include
    include_attachments: NotRequired[bool]
    include_corpus: NotRequired[bool]
    corpus_mode: NotRequired[str]  # "semantic", "graph", "hybrid"
    include_workspace: NotRequired[bool]
    workspace_filters: NotRequired[list[str]]  # Glob patterns


class SystemPromptOutput(TypedDict, total=False):
    """Output from system_prompt_parts filters."""

    content: str
    priority: NotRequired[int]
    source: NotRequired[str]


class HistoryOutput(TypedDict, total=False):
    """Output from history_parts filters."""

    messages: list[dict[str, Any]]
    source: NotRequired[str]


class UserPromptOutput(TypedDict, total=False):
    """Output from user_prompt_parts filters."""

    content: str
    source: NotRequired[str]


__all__ = [
    "FilterContextParams",
    "PerceptionConfig",
    "SystemPromptOutput",
    "HistoryOutput",
    "UserPromptOutput",
]

