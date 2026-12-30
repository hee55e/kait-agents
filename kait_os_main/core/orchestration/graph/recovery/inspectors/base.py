"""Base interface for context inspectors."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

# KAIT imports
# from ..engine import RecoveryContext (Circular import 방지를 위해 TYPE_CHECKING 사용 권장하지만 여기선 간단히 처리)


class Severity(Enum):
    INFO = auto()
    WARNING = auto()
    ERROR = auto()
    CRITICAL = auto()


@dataclass
class DiagnosticIssue:
    """단일 진단 문제점"""

    code: str
    message: str
    severity: Severity
    location: str  # e.g., "message_history[3]", "input.image_url"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity.name,
            "location": self.location,
            "details": self.details,
        }


class ContextInspector(ABC):
    """
    문맥 검사관 (Context Inspector)

    에러 발생 시점의 메모리(RecoveryContext)를 정밀 스캔하여
    로그만으로는 알 수 없는 논리적/구조적 결함을 찾아냅니다.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Inspector 이름"""
        pass

    @abstractmethod
    async def inspect(self, ctx: Any) -> list[DiagnosticIssue]:
        """
        컨텍스트를 검사하여 문제점을 보고합니다.

        Args:
            ctx: RecoveryContext (Any로 타입 힌트 완화하여 순환 참조 회피)

        Returns:
            발견된 이슈 리스트
        """
        pass
