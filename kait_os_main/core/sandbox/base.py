"""
Sandbox 기본 인터페이스
모든 Sandbox 구현의 추상 베이스
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any

from kait_os_main.core.config import Config


class SandboxStatus(Enum):
    """Sandbox 실행 상태"""

    SUCCESS = "success"
    TIMEOUT = "timeout"
    MEMORY_LIMIT = "memory_limit"
    PERMISSION_DENIED = "permission_denied"
    EXECUTION_ERROR = "execution_error"


@dataclass
class SandboxConfig:
    """Sandbox 설정"""

    # 리소스 제한
    timeout_seconds: int = Config.SANDBOX_TIMEOUT_SECONDS
    max_memory_mb: int = 512
    max_cpu_percent: float = 100.0

    # 권한 설정
    allow_network: bool = False
    allow_filesystem_read: bool = False
    allow_filesystem_write: bool = False
    allow_subprocess: bool = False

    # 허용된 모듈 (Python 전용)
    allowed_modules: list[str] = None

    # 작업 디렉토리
    working_directory: str | None = None

    # 실행 모드 (성능/편의성 vs 보안)
    use_isolation: bool = True  # False면 현재 프로세스에서 실행 (Fast Path)

    def __post_init__(self):
        if self.allowed_modules is None:
            # 기본 안전한 모듈만 허용
            self.allowed_modules = [
                "math",
                "json",
                "datetime",
                "time",
                "re",
                "collections",
                "itertools",
                "string",
                "random",
                "copy",
                "decimal",
                "fractions",
            ]


@dataclass
class SandboxResult:
    """Sandbox 실행 결과"""

    status: SandboxStatus
    output: Any
    stdout: str = ""
    stderr: str = ""
    execution_time_ms: float = 0.0
    memory_used_mb: float = 0.0
    error_message: str | None = None

    @property
    def success(self) -> bool:
        """실행 성공 여부"""
        return self.status == SandboxStatus.SUCCESS

    def to_dict(self) -> dict:
        """딕셔너리 변환"""
        return {
            "status": self.status.value,
            "output": self.output,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "execution_time_ms": self.execution_time_ms,
            "memory_used_mb": self.memory_used_mb,
            "error_message": self.error_message,
            "success": self.success,
        }


class BaseSandbox(ABC):
    """
    Sandbox 추상 베이스 클래스

    모든 Sandbox 구현 (Python, JS, etc.)은 이 클래스를 상속
    """

    def __init__(self, config: SandboxConfig | None = None):
        """
        Args:
            config: Sandbox 설정 (None이면 기본값 사용)
        """
        self.config = config or SandboxConfig()

    @abstractmethod
    async def execute(self, code: str, context: dict[str, Any] | None = None) -> SandboxResult:
        """
        코드를 격리된 환경에서 실행

        Args:
            code: 실행할 코드
            context: 실행 컨텍스트 (변수, 함수 등)

        Returns:
            SandboxResult: 실행 결과
        """
        pass

    @abstractmethod
    async def validate_code(self, code: str) -> tuple[bool, str | None]:
        """
        코드 안전성 사전 검증

        Args:
            code: 검증할 코드

        Returns:
            (안전 여부, 에러 메시지)
        """
        pass

    def _check_resource_limits(self, result: SandboxResult) -> SandboxResult:
        """리소스 제한 검증"""
        if result.execution_time_ms > self.config.timeout_seconds * 1000:
            result.status = SandboxStatus.TIMEOUT
            result.error_message = f"Timeout: {result.execution_time_ms:.2f}ms > {self.config.timeout_seconds}s"

        if result.memory_used_mb > self.config.max_memory_mb:
            result.status = SandboxStatus.MEMORY_LIMIT
            result.error_message = f"Memory limit: {result.memory_used_mb:.2f}MB > {self.config.max_memory_mb}MB"

        return result
