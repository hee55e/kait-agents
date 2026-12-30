"""Auth context contracts."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from kait_os_main.db_models.user import User


@dataclass(frozen=True)
class ConversationAuthContext:
    """Conversation endpoint auth context."""

    user: User
    auth_type: str  # jwt | user_api_key | ai_instance_token
    bound_ai_instance_id: UUID | None = None


@dataclass(frozen=True)
class OpenAIAuthContext:
    """OpenAI-compatible endpoint auth context."""

    user: User
    auth_type: str  # user_api_key | ai_instance_token
    bound_ai_instance_id: UUID | None = None
