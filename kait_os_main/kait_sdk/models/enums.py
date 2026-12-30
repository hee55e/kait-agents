"""
KAIT SDK Enums - All enumeration types
"""

from enum import Enum

from kait_os_main.core.common.events import EventType as RuntimeEventType


class EdgeType(str, Enum):
    """그래프 엣지 타입"""

    LINEAR = "linear"
    CONDITIONAL = "conditional"
    PARALLEL = "parallel"
    CYCLIC = "cyclic"
    SELECTIVE = "selective"


SSEEventType = RuntimeEventType


class SessionType(str, Enum):
    """World Session 타입"""

    PRIVATE = "private"
    PUBLIC = "public"
    INVITE_ONLY = "invite_only"


class ParticipantType(str, Enum):
    """참가자 타입"""

    USER = "user"
    AI = "ai"
    REMOTE_USER = "remote_user"
    REMOTE_AI = "remote_ai"


class TurnAction(str, Enum):
    """턴 액션"""

    COMPLETE = "complete"
    INVOKE_AI = "invoke_ai"
    CONTINUE = "continue"
    DELEGATE = "delegate"
