"""
복구 전략 (Recovery Strategies) 퍼블릭 파사드.

외부 모듈은 이 경로만 통해 전략 타입을 import한다.
"""

from .base import RecoveryContext, RecoveryStrategy, StrategyResult
from .fallback import FallbackStrategy
from .model_fallback import ModelFallbackStrategy
from .rate_limit import RateLimitStrategy
from .retry import RetryStrategy
from .skip import SkipStrategy
from .transform import TransformStrategy

__all__ = [
    "RecoveryContext",
    "RecoveryStrategy",
    "StrategyResult",
    "RetryStrategy",
    "FallbackStrategy",
    "SkipStrategy",
    "TransformStrategy",
    "RateLimitStrategy",
    "ModelFallbackStrategy",
]
