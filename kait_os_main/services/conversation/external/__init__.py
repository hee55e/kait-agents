"""External messenger bridge domain for conversation service."""

from .contracts import ExternalMessageResult, ExternalStreamEventCallback
from .core import build_external_conversation_request, process_external_message
from .runtime import (
    build_deterministic_messenger_session_id,
    resolve_messenger_session_no_commit,
)

__all__ = [
    "ExternalMessageResult",
    "ExternalStreamEventCallback",
    "build_deterministic_messenger_session_id",
    "build_external_conversation_request",
    "process_external_message",
    "resolve_messenger_session_no_commit",
]
