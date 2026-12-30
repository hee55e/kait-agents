"""
Sessions module - All session types for KAIT

This module contains the refactored session architecture,
extracted from ConversationService and WorldSessionService.

Registry 패턴으로 세션 타입 관리:
- session_registry.create("personal", ...) -> PersonalSession
- session_registry.create("world", ...) -> WorldSession
- session_registry.list_types() -> ["personal", "world"]
"""

from .base.base_session import BaseSession
from .personal.personal_session import PersonalSession
from .registry import SessionRegistry, session_registry
from .world.world_session import WorldSession

__all__ = [
    "BaseSession",
    "PersonalSession",
    "WorldSession",
    "SessionRegistry",
    "session_registry",
]
