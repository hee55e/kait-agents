from __future__ import annotations

from typing import Any


AnyDict = dict[str, Any]

# Graph structure
GraphDefinition = dict[str, Any]  # Will be typed later

# Message types (LLM API)
Message = dict[str, Any]  # Will be typed per provider
MessageList = list[Message]


__all__ = [
    "AnyDict",
    "GraphDefinition",
    "Message",
    "MessageList",
]

