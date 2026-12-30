"""Internal implementation facade for OpenAI formatter parts."""

from __future__ import annotations

from importlib import import_module

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "OpenAIMediaTypeMixin": ("core.media_types", "OpenAIMediaTypeMixin"),
    "OpenAIHistoricalAttachmentMixin": ("core.historical_attachment", "OpenAIHistoricalAttachmentMixin"),
    "OpenAIResponsesInputEntryMixin": ("execution.input_entries", "OpenAIResponsesInputEntryMixin"),
    "OpenAIResponsesToolOutputMixin": ("execution.tool_output", "OpenAIResponsesToolOutputMixin"),
    "OpenAIResponsesReplayItemMixin": ("execution.replay_items", "OpenAIResponsesReplayItemMixin"),
    "OpenAIGeneratedImageHistoryMixin": ("execution.image_history", "OpenAIGeneratedImageHistoryMixin"),
    "OpenAIChatToolCallMixin": ("execution.chat_tool_calls", "OpenAIChatToolCallMixin"),
    "OpenAIResponsesInputMixin": ("execution.responses_input", "OpenAIResponsesInputMixin"),
}

__all__ = [
    "OpenAIChatToolCallMixin",
    "OpenAIGeneratedImageHistoryMixin",
    "OpenAIHistoricalAttachmentMixin",
    "OpenAIMediaTypeMixin",
    "OpenAIResponsesInputEntryMixin",
    "OpenAIResponsesInputMixin",
    "OpenAIResponsesReplayItemMixin",
    "OpenAIResponsesToolOutputMixin",
]


def __getattr__(name: str) -> object:
    if name not in _EXPORT_MAP:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_rel, attr = _EXPORT_MAP[name]
    module = import_module(f"{__name__}.{module_rel}")
    value = getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(list(globals().keys()) + __all__)
