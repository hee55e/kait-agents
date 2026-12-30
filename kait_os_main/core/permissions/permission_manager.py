"""
Permission Manager
권한 관리 및 검사 로직
"""

from typing import Any

from .permission import Permission, PermissionContext, PermissionLevel, PermissionResult, PermissionType


class PermissionManager:
    """
    권한 관리자

    권한 목록을 관리하고, 주어진 컨텍스트에 대해 권한을 검사합니다.

    우선순위:
    1. DENY (명시적 거부) - 최우선
    2. ALLOW (명시적 허용)
    3. DEFAULT (기본 정책)

    Example:
        manager = PermissionManager()

        # 권한 추가
        manager.add_permission(Permission(
            type=PermissionType.FILESYSTEM_READ,
            level=PermissionLevel.ALLOW,
            scope={"paths": ["/data/*"]}
        ))

        # 권한 검사
        context = PermissionContext(
            permission_type=PermissionType.FILESYSTEM_READ,
            resource="/data/users.json"
        )
        result = manager.check(context)

        if result.granted:
            # 허용됨
            pass
        else:
            # 거부됨
            print(result.reason)
    """

    def __init__(self, default_policy: PermissionLevel = PermissionLevel.DENY):
        """
        Args:
            default_policy: 기본 정책 (권한이 명시되지 않은 경우)
                          DENY (기본): 명시되지 않으면 거부
                          ALLOW: 명시되지 않으면 허용 (비권장)
        """
        self.permissions: list[Permission] = []
        self.default_policy = default_policy

    def add_permission(self, permission: Permission):
        """권한 추가"""
        self.permissions.append(permission)

    def remove_permission(self, permission: Permission):
        """권한 제거"""
        if permission in self.permissions:
            self.permissions.remove(permission)

    def clear_permissions(self):
        """모든 권한 제거"""
        self.permissions.clear()

    def check(self, context: PermissionContext) -> PermissionResult:
        """
        권한 검사

        우선순위:
        1. DENY가 매칭되면 즉시 거부
        2. ALLOW가 매칭되면 허용
        3. 아무것도 매칭 안되면 기본 정책 적용

        Args:
            context: 권한 검사 컨텍스트

        Returns:
            PermissionResult: 검사 결과
        """
        deny_match = None
        allow_match = None

        # 매칭되는 권한 찾기
        for permission in self.permissions:
            if permission.matches(context):
                if permission.level == PermissionLevel.DENY:
                    deny_match = permission
                    break  # DENY는 최우선이므로 즉시 중단
                elif permission.level == PermissionLevel.ALLOW:
                    allow_match = permission
                    # 계속 검색 (DENY가 있을 수 있음)

        # 1. DENY 매칭
        if deny_match:
            return PermissionResult.deny(reason=f"명시적 거부: {deny_match.description or deny_match.type.value}")

        # 2. ALLOW 매칭
        if allow_match:
            return PermissionResult.allow(
                permission=allow_match, reason=f"명시적 허용: {allow_match.description or allow_match.type.value}"
            )

        # 3. 기본 정책
        if self.default_policy == PermissionLevel.ALLOW:
            return PermissionResult.allow(reason="기본 정책: 허용")
        else:
            return PermissionResult.deny(reason="기본 정책: 거부 (권한 없음)")

    def check_multiple(self, contexts: list[PermissionContext]) -> list[PermissionResult]:
        """여러 권한을 한번에 검사"""
        return [self.check(ctx) for ctx in contexts]

    def grant(self, permission_type: PermissionType, scope: dict[str, Any] = None, description: str = "") -> Permission:
        """
        권한 허용 (편의 메서드)

        Args:
            permission_type: 권한 타입
            scope: 권한 범위
            description: 설명

        Returns:
            생성된 Permission 객체
        """
        permission = Permission(type=permission_type, level=PermissionLevel.ALLOW, scope=scope, description=description)
        self.add_permission(permission)
        return permission

    def deny(self, permission_type: PermissionType, scope: dict[str, Any] = None, description: str = "") -> Permission:
        """
        권한 거부 (편의 메서드)

        Args:
            permission_type: 권한 타입
            scope: 권한 범위
            description: 설명

        Returns:
            생성된 Permission 객체
        """
        permission = Permission(type=permission_type, level=PermissionLevel.DENY, scope=scope, description=description)
        self.add_permission(permission)
        return permission

    def to_dict(self) -> dict[str, Any]:
        """딕셔너리로 변환 (저장용)"""
        return {
            "default_policy": self.default_policy.value,
            "permissions": [
                {
                    "type": p.type.value,
                    "level": p.level.value,
                    "scope": p.scope,
                    "description": p.description,
                    "conditions": p.conditions,
                }
                for p in self.permissions
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PermissionManager":
        """딕셔너리에서 복원"""
        default_policy = PermissionLevel(data.get("default_policy", PermissionLevel.DENY.value))
        manager = cls(default_policy=default_policy)

        for perm_data in data.get("permissions", []):
            permission = Permission(
                type=PermissionType(perm_data["type"]),
                level=PermissionLevel(perm_data["level"]),
                scope=perm_data.get("scope"),
                description=perm_data.get("description", ""),
                conditions=perm_data.get("conditions"),
            )
            manager.add_permission(permission)

        return manager


# 사전 정의된 프리셋


class PermissionPresets:
    """자주 사용되는 권한 프리셋"""

    @staticmethod
    def sandbox_minimal() -> PermissionManager:
        """
        최소 Sandbox 권한
        - 코드 실행만 허용
        - 파일시스템, 네트워크, 서브프로세스 모두 거부
        """
        manager = PermissionManager(default_policy=PermissionLevel.DENY)

        # Python/JS 코드 실행 허용
        manager.grant(PermissionType.CODE_EXECUTE_PYTHON, description="Python 실행 허용")
        manager.grant(PermissionType.CODE_EXECUTE_JS, description="JS 실행 허용")

        return manager

    @staticmethod
    def sandbox_safe() -> PermissionManager:
        """
        안전한 Sandbox 권한
        - 코드 실행 허용
        - 특정 경로만 읽기 허용
        - HTTPS만 허용 (특정 도메인)
        """
        manager = PermissionManager(default_policy=PermissionLevel.DENY)

        # 코드 실행
        manager.grant(PermissionType.CODE_EXECUTE_PYTHON)
        manager.grant(PermissionType.CODE_EXECUTE_JS)

        # 파일시스템 (읽기 전용, 특정 경로)
        manager.grant(
            PermissionType.FILESYSTEM_READ,
            scope={"paths": ["/data/*", "/config/*.json"]},
            description="데이터 디렉토리 읽기 허용",
        )

        # 네트워크 (HTTPS만, 특정 도메인)
        manager.grant(
            PermissionType.NETWORK_HTTPS,
            scope={"domains": ["api.openai.com", "*.googleapis.com"]},
            description="특정 API 호출 허용",
        )

        return manager

    @staticmethod
    def ai_tool_execution() -> PermissionManager:
        """
        AI 도구 실행 권한
        - LLM 호출 허용
        - 도구 호출 허용
        - API 호출 허용
        - 제한된 파일시스템 접근
        """
        manager = PermissionManager(default_policy=PermissionLevel.DENY)

        # AI/LLM
        manager.grant(PermissionType.LLM_CALL, description="LLM 호출 허용")
        manager.grant(PermissionType.TOOL_CALL, description="도구 호출 허용")

        # API
        manager.grant(PermissionType.API_CALL, description="API 호출 허용")
        manager.grant(PermissionType.CONNECTOR_USE, description="Connector 사용 허용")

        # 파일시스템 (제한적)
        manager.grant(
            PermissionType.FILESYSTEM_READ, scope={"paths": ["/workspace/*"]}, description="워크스페이스 읽기 허용"
        )
        manager.grant(
            PermissionType.FILESYSTEM_WRITE,
            scope={"paths": ["/workspace/output/*"]},
            description="워크스페이스 출력 디렉토리 쓰기 허용",
        )

        # 네트워크
        manager.grant(PermissionType.NETWORK_HTTPS, description="HTTPS 허용")

        return manager

    @staticmethod
    def unrestricted() -> PermissionManager:
        """
        제한 없음 (개발/디버깅용)
        ⚠️ 프로덕션에서 사용 금지!
        """
        manager = PermissionManager(default_policy=PermissionLevel.ALLOW)
        return manager
