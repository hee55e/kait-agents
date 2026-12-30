# 파일명: tools/handlers/base.py
"""
UTCP 핸들러 기본 인터페이스

모든 provider type 핸들러가 구현해야 하는 ABC와 실행 컨텍스트 정의.

DSL Readiness:
- HandlerResultDict: 구조화된 핸들러 응답 타입
- HandlerProtocol: 타입 체커용 Protocol (ABC와 별개)
- HandlerContext: 실행 컨텍스트 계약

설계 문서: docs/HANDLER_REGISTRY_ARCHITECTURE.md
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, Protocol, Union, runtime_checkable

from typing_extensions import TypedDict

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate

# ============================================================================
# DSL-Ready Type Contracts
# ============================================================================


class HandlerResultDict(TypedDict, total=False):
    """
    Structured handler response format.

    DSL Contract: Handlers MAY return this structure instead of plain str.
    The tool_executor will handle both formats.
    """

    # Core result
    success: bool
    data: Any  # Parsed JSON or raw data
    raw: str  # Original string response

    # Metadata
    status_code: NotRequired[int]  # HTTP status code if applicable
    headers: NotRequired[dict[str, str]]
    content_type: NotRequired[str]

    # Error information
    error: NotRequired[str]
    error_code: NotRequired[str]

    # Streaming/async metadata
    is_streaming: NotRequired[bool]
    execution_time_ms: NotRequired[float]


class HandlerManifestDict(TypedDict, total=False):
    """
    Schema for handler manifest.json files.

    DSL Contract: Manifest files are validated against this shape.
    """

    handler_name: str
    provider_types: list[str]
    entry_point: str
    class_name: str
    category: Literal["simple", "context", "complex"]
    required_extras: list[str]
    description: str
    version: str
    author: str
    capabilities: dict[str, bool]
    security: dict[str, Any]


@runtime_checkable
class HandlerProtocol(Protocol):
    """
    Protocol for handler type checking.

    DSL Contract: Any handler implementation must satisfy this protocol.
    This is separate from BaseHandler ABC for structural typing support.
    """

    PROVIDER_TYPES: set[str]
    CATEGORY: str
    REQUIRED_EXTRAS: set[str]

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: "HandlerContext"
    ) -> str | HandlerResultDict: ...

    def validate_context(self, context: "HandlerContext") -> str | None: ...


# Type alias for handler return value
HandlerResult = Union[str, HandlerResultDict]


# ============================================================================
# Runtime Types
# ============================================================================


@dataclass
class HandlerContext:
    """
    핸들러 실행에 필요한 컨텍스트

    모든 핸들러에 동일한 형태로 전달되어 일관된 인터페이스 제공.

    Attributes:
        db: operation-scoped database session (when the handler declares ``required_extras: ["db"]``)
        unit_of_work: operation-scoped session factory capability for phase-split handlers
        user: User - 현재 사용자 객체
        session_id: 채팅 세션 ID
        ai_instance_id: AI 인스턴스 ID
        timeout_seconds: 실행 타임아웃 (초)
        extras: 핸들러별 추가 의존성 (tool_executor, websocket_manager 등)
    """

    db: Any = None
    unit_of_work: Any = None
    user: Any = None
    session_id: str | None = None
    ai_instance_id: str | None = None
    timeout_seconds: int = 120
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def user_id(self) -> str | None:
        """사용자 ID 추출 (편의 프로퍼티)"""
        resolved = extract_user_id_candidate(self.user)
        if resolved is None:
            return None
        return str(resolved)


class BaseHandler(ABC):
    """
    모든 UTCP 핸들러의 기본 인터페이스

    새 핸들러 추가 시:
    1. 이 클래스를 상속
    2. PROVIDER_TYPES에 처리할 provider_type 목록 정의
    3. CATEGORY를 적절히 설정 (simple, context, complex)
    4. execute() 메서드 구현
    5. manifest.json 추가 및 entry_point/class_name 등록

    Example:
        class MyHandler(BaseHandler):
            PROVIDER_TYPES = {"my_type", "my_type_alias"}
            CATEGORY = "simple"

            async def execute(self, provider, args, manual, context):
                ...
    """

    # 이 핸들러가 처리하는 provider_type 목록
    # 예: {"http", "https"} 또는 {"websocket", "ws", "wss"}
    PROVIDER_TYPES: set[str] = frozenset()

    # 핸들러 카테고리:
    # - "simple": 상태 없음, 싱글톤으로 재사용 가능
    # - "context": db, user 컨텍스트 필요
    # - "complex": 외부 서비스 의존성, 매번 새 인스턴스 생성
    CATEGORY: str = "simple"

    # 이 핸들러에 필요한 runtime capability 목록.
    # Handler manifest의 ``required_extras``가 runtime SSOT이며 class 값은
    # manifest 없는 호환 handler용 fallback이다. ``db``는 HandlerContext.db로
    # 주입되며 일반 extras와 분리한다.
    REQUIRED_EXTRAS: set[str] = frozenset()

    def __init__(self, timeout_seconds: int = 120):
        """
        핸들러 초기화

        Args:
            timeout_seconds: 기본 타임아웃 (초)
        """
        self.timeout_seconds = timeout_seconds

    @abstractmethod
    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: HandlerContext
    ) -> HandlerResult:
        """
        UTCP 도구 실행

        Args:
            provider: tool_provider 설정 (url_template, http_method 등)
            args: 도구 인자 (사용자 입력)
            manual: 전체 UTCP 매뉴얼
            context: 실행 컨텍스트 (db, user, extras 등)

        Returns:
            HandlerResult - 문자열 또는 HandlerResultDict
            (기존 str 반환도 하위 호환으로 지원됨)
        """
        pass

    def validate_context(self, context: HandlerContext) -> str | None:
        """
        컨텍스트 유효성 검증

        핸들러에 필요한 extras가 모두 있는지 확인.

        Args:
            context: 검증할 컨텍스트

        Returns:
            에러 메시지 또는 None (유효한 경우)
        """
        missing = []

        for key in self.REQUIRED_EXTRAS:
            if key == "db":
                if context.db is None:
                    missing.append(key)
                continue
            if key not in context.extras or context.extras[key] is None:
                missing.append(key)

        if missing:
            return f"Missing required extras: {', '.join(missing)}"

        return None


class HandlerError(Exception):
    """핸들러 실행 중 발생하는 예외"""

    def __init__(self, message: str, provider_type: str = None, cause: Exception = None):
        super().__init__(message)
        self.provider_type = provider_type
        self.cause = cause


class HandlerNotFoundError(HandlerError):
    """등록되지 않은 provider_type 요청 시 발생"""

    pass


class HandlerValidationError(HandlerError):
    """핸들러 컨텍스트 검증 실패 시 발생"""

    pass
