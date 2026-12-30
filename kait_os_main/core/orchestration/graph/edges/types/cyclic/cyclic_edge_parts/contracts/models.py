from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import Any, TypeAlias


class CycleStrategy(Enum):
    """순환 전략."""

    FIXED_COUNT = "fixed_count"
    CONDITIONAL = "conditional"
    TIME_BASED = "time_based"
    EXPONENTIAL_BACKOFF = "exponential_backoff"
    ADAPTIVE = "adaptive"
    MANUAL = "manual"


ConditionValue: TypeAlias = dict[str, Any] | Callable[[dict[str, Any]], Any] | str
