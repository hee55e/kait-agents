"""Core orchestration for external messenger conversation bridge."""

from .service import build_external_conversation_request, process_external_message

__all__ = ["build_external_conversation_request", "process_external_message"]
