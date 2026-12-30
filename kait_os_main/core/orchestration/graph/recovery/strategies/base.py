from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..patterns import ErrorCategory


@dataclass
class RecoveryContext:
    """복구 컨텍스트"""

    error: Exception
    error_category: ErrorCategory
    node_id: str
    node_data: dict[str, Any]
    attempt: int = 0
    max_attempts: int = 3
    execution_context: Any | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_last_attempt(self) -> bool:
        return self.attempt >= self.max_attempts


@dataclass
class StrategyResult:
    """복구 전략 실행 결과"""

    success: bool
    action_taken: str
    output: Any | None = None
    should_continue: bool = True
    modified_input: Any | None = None
    modified_config: dict[str, Any] | None = None
    message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class RecoveryStrategy(ABC):
    """복구 전략 기본 클래스"""

    @property
    @abstractmethod
    def name(self) -> str:
        """전략 이름"""
        pass

    @property
    def priority(self) -> int:
        """우선순위 (높을수록 먼저 시도)"""
        return 0

    @abstractmethod
    def can_handle(self, ctx: RecoveryContext) -> bool:
        """이 전략이 해당 에러를 처리할 수 있는지 확인"""
        pass

    @abstractmethod
    async def execute(self, ctx: RecoveryContext) -> StrategyResult:
        """복구 전략 실행"""
        pass
