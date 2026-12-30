"""
Permission 핵심 정의
권한 타입, 레벨, 컨텍스트 및 결과
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class PermissionType(Enum):
    """권한 타입"""

    # 파일시스템
    FILESYSTEM_READ = "filesystem_read"
    FILESYSTEM_WRITE = "filesystem_write"
    FILESYSTEM_DELETE = "filesystem_delete"
    FILESYSTEM_EXECUTE = "filesystem_execute"

    # 네트워크
    NETWORK_HTTP = "network_http"
    NETWORK_HTTPS = "network_https"
    NETWORK_WEBSOCKET = "network_websocket"
    NETWORK_CUSTOM = "network_custom"

    # 프로세스
    SUBPROCESS_SPAWN = "subprocess_spawn"
    SUBPROCESS_SHELL = "subprocess_shell"

    # 시스템
    SYSTEM_ENV_READ = "system_env_read"
    SYSTEM_ENV_WRITE = "system_env_write"
    SYSTEM_INFO = "system_info"

    # 데이터베이스
    DATABASE_READ = "database_read"
    DATABASE_WRITE = "database_write"
    DATABASE_DELETE = "database_delete"

    # API/외부 서비스
    API_CALL = "api_call"
    CONNECTOR_USE = "connector_use"

    # 코드 실행
    CODE_EXECUTE_PYTHON = "code_execute_python"
    CODE_EXECUTE_JS = "code_execute_js"
    CODE_EXECUTE_SHELL = "code_execute_shell"

    # AI/LLM
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"


class PermissionLevel(Enum):
    """권한 레벨 (우선순위)"""

    DENY = 0  # 명시적 거부 (최우선)
    ALLOW = 1  # 명시적 허용
    DEFAULT = 2  # 기본 정책 따름


@dataclass
class Permission:
    """
    개별 권한 정의

    Examples:
        # 파일시스템 읽기 허용 (특정 경로만)
        Permission(
            type=PermissionType.FILESYSTEM_READ,
            level=PermissionLevel.ALLOW,
            scope={"paths": ["/data/*", "/config/*.json"]}
        )

        # 네트워크 HTTPS 허용 (특정 도메인만)
        Permission(
            type=PermissionType.NETWORK_HTTPS,
            level=PermissionLevel.ALLOW,
            scope={"domains": ["api.example.com", "*.openai.com"]}
        )

        # 서브프로세스 명시적 거부
        Permission(
            type=PermissionType.SUBPROCESS_SPAWN,
            level=PermissionLevel.DENY
        )
    """

    type: PermissionType
    level: PermissionLevel

    # 권한 범위 (타입별로 다름)
    scope: dict[str, Any] | None = None

    # 메타데이터
    description: str = ""
    created_at: datetime = field(default_factory=datetime.now)

    # 조건부 권한 (선택적)
    conditions: dict[str, Any] | None = None  # 시간, 사용자, 컨텍스트 기반 조건

    def matches(self, context: "PermissionContext") -> bool:
        """
        권한이 주어진 컨텍스트와 일치하는지 확인

        Args:
            context: 검사할 컨텍스트

        Returns:
            일치 여부
        """
        # 1. 타입 일치 확인
        if self.type != context.permission_type:
            return False

        # 2. Scope 확인 (타입별로 다름)
        if self.scope:
            if not self._check_scope(context):
                return False

        # 3. 조건 확인 (있을 경우)
        if self.conditions:
            if not self._check_conditions(context):
                return False

        return True

    def _check_scope(self, context: "PermissionContext") -> bool:
        """Scope 매칭 확인"""
        # 파일시스템 경로 확인
        if self.type in [
            PermissionType.FILESYSTEM_READ,
            PermissionType.FILESYSTEM_WRITE,
            PermissionType.FILESYSTEM_DELETE,
            PermissionType.FILESYSTEM_EXECUTE,
        ]:
            allowed_paths = self.scope.get("paths", [])
            requested_path = context.resource

            if not requested_path:
                return False

            # 경로 매칭 (와일드카드 지원)
            return self._match_path(requested_path, allowed_paths)

        # 네트워크 도메인 확인
        elif self.type in [PermissionType.NETWORK_HTTP, PermissionType.NETWORK_HTTPS, PermissionType.NETWORK_WEBSOCKET]:
            allowed_domains = self.scope.get("domains", [])
            requested_domain = context.resource

            if not requested_domain:
                return False

            return self._match_domain(requested_domain, allowed_domains)

        # API/Connector 확인
        elif self.type == PermissionType.API_CALL:
            allowed_apis = self.scope.get("apis", [])
            requested_api = context.resource
            return requested_api in allowed_apis if requested_api else True

        elif self.type == PermissionType.CONNECTOR_USE:
            allowed_connectors = self.scope.get("connectors", [])
            requested_connector = context.resource
            return requested_connector in allowed_connectors if requested_connector else True

        # Scope가 정의되었지만 매칭 로직이 없으면 거부
        return True

    def _check_conditions(self, context: "PermissionContext") -> bool:
        """조건부 권한 확인 (시간, 사용자 등)"""
        # 시간 기반 조건
        if "time_window" in self.conditions:
            # TODO: 시간 윈도우 체크
            pass

        # 사용자 기반 조건
        if "user_id" in self.conditions:
            allowed_users = self.conditions["user_id"]
            if context.user_id not in allowed_users:
                return False

        # 커스텀 조건
        if "custom" in self.conditions:
            # TODO: 커스텀 조건 평가
            pass

        return True

    @staticmethod
    def _match_path(path: str, patterns: list[str]) -> bool:
        """경로 패턴 매칭 (와일드카드 지원)"""
        import fnmatch
        from pathlib import Path

        path_obj = Path(path).resolve()

        for pattern in patterns:
            pattern_obj = Path(pattern).resolve()

            # 와일드카드 매칭
            if fnmatch.fnmatch(str(path_obj), str(pattern_obj)):
                return True

            # 디렉토리 포함 여부 확인
            try:
                path_obj.relative_to(pattern_obj)
                return True
            except ValueError:
                continue

        return False

    @staticmethod
    def _match_domain(domain: str, patterns: list[str]) -> bool:
        """도메인 패턴 매칭 (와일드카드 지원)"""
        import fnmatch

        for pattern in patterns:
            # *.example.com 형태의 와일드카드 지원
            if fnmatch.fnmatch(domain, pattern):
                return True

        return False


@dataclass
class PermissionContext:
    """
    권한 검사 컨텍스트

    권한을 요청하는 상황의 모든 정보를 담음
    """

    permission_type: PermissionType
    resource: str | None = None  # 파일 경로, URL, API 이름 등
    action: str = ""  # 구체적인 액션 설명

    # 요청자 정보
    user_id: str | None = None
    ai_instance_id: str | None = None
    processor_id: str | None = None

    # 추가 메타데이터
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)


@dataclass
class PermissionResult:
    """권한 검사 결과"""

    granted: bool  # 허용 여부
    permission: Permission | None = None  # 적용된 권한 (있을 경우)
    reason: str = ""  # 거부/허용 이유

    @property
    def denied(self) -> bool:
        """거부 여부"""
        return not self.granted

    @staticmethod
    def allow(permission: Permission = None, reason: str = "권한 허용") -> "PermissionResult":
        """허용 결과 생성"""
        return PermissionResult(granted=True, permission=permission, reason=reason)

    @staticmethod
    def deny(reason: str = "권한 거부") -> "PermissionResult":
        """거부 결과 생성"""
        return PermissionResult(granted=False, reason=reason)
