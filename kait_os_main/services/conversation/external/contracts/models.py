"""Models and callback types for external messenger processing."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from kait_os_main.core.common.content import UniversalContent

ExternalStreamEventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


ExternalDeliveryOutcome = Literal["complete", "partial", "timeout", "failed"]


@dataclass
class ExternalMessageResult:
    """외부 메시지 처리 결과 (텍스트 + 멀티모달 첨부)."""

    text: str
    content: UniversalContent
    session_id: UUID | None = None
    attachments: list[dict[str, Any]] = field(default_factory=list)
    outcome: ExternalDeliveryOutcome = "complete"
    terminal: bool = True
    continuation_available: bool = False
    terminal_event_observed: bool = False


__all__ = ["ExternalDeliveryOutcome", "ExternalStreamEventCallback", "ExternalMessageResult"]
