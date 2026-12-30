# 파일명: core/orchestration/graph/recovery/__init__.py
"""
Global Error Recovery Engine - 자가 치유 시스템

Phase 4: Self-Healing Loop
그래프 실행 중 발생하는 에러를 자동으로 감지, 분류, 복구합니다.

Phase 5: Failure to Knowledge Loop
복구 경험을 지식으로 승화시켜 자가 진화를 구현합니다.
"""

from .engine import (
    RecoveryAction,
    RecoveryEngine,
    RecoveryResult,
)
from .knowledge_loop import (
    KnowledgeEntry,
    KnowledgeLoop,
    KnowledgeType,
    RecoveryExperience,
    get_default_knowledge_loop,
    set_corpus_callback,
)
from .patterns import (
    ErrorCategory,
    ErrorPattern,
    PatternMatcher,
)
from .strategies import (
    FallbackStrategy,
    RecoveryStrategy,
    RetryStrategy,
    SkipStrategy,
    TransformStrategy,
)

__all__ = [
    # Engine
    "RecoveryEngine",
    "RecoveryResult",
    "RecoveryAction",
    # Strategies
    "RecoveryStrategy",
    "RetryStrategy",
    "FallbackStrategy",
    "SkipStrategy",
    "TransformStrategy",
    # Patterns
    "ErrorPattern",
    "ErrorCategory",
    "PatternMatcher",
    # Knowledge Loop (Phase 5)
    "KnowledgeLoop",
    "KnowledgeEntry",
    "KnowledgeType",
    "RecoveryExperience",
    "get_default_knowledge_loop",
    "set_corpus_callback",
]
