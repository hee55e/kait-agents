"""
Permission Decorators
함수/메서드에 권한 검사를 추가하는 데코레이터
"""

from collections.abc import Callable
from functools import wraps

from .permission import PermissionContext, PermissionType
from .permission_manager import PermissionManager


class PermissionDeniedError(Exception):
    """권한 거부 예외"""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Permission denied: {reason}")


def require_permission(
    permission_type: PermissionType, resource_param: str | None = None, manager_param: str = "permission_manager"
):
    """
    함수 실행에 권한이 필요함을 선언하는 데코레이터

    Args:
        permission_type: 필요한 권한 타입
        resource_param: 리소스 정보를 가져올 파라미터 이름 (옵션)
        manager_param: PermissionManager 객체를 가져올 파라미터 이름 (기본: "permission_manager")

    Example:
        @require_permission(
            PermissionType.FILESYSTEM_READ,
            resource_param="file_path"
        )
        async def read_file(file_path: str, permission_manager: PermissionManager):
            # 권한 검사 통과 시에만 실행됨
            with open(file_path) as f:
                return f.read()

        # 사용
        manager = PermissionManager()
        manager.grant(PermissionType.FILESYSTEM_READ, scope={"paths": ["/data/*"]})

        result = await read_file("/data/test.txt", permission_manager=manager)
    """

    def decorator(func: Callable):
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            # PermissionManager 가져오기
            manager = kwargs.get(manager_param)
            if not manager:
                raise ValueError(f"'{manager_param}' parameter is required but not provided")

            if not isinstance(manager, PermissionManager):
                raise ValueError(f"'{manager_param}' must be a PermissionManager instance")

            # 리소스 정보 가져오기
            resource = None
            if resource_param:
                resource = kwargs.get(resource_param)
                if resource is None and len(args) > 0:
                    # 위치 인자에서 찾기 시도
                    # TODO: 파라미터 이름과 위치를 매핑하는 로직
                    pass

            # 권한 컨텍스트 생성
            context = PermissionContext(permission_type=permission_type, resource=resource, action=func.__name__)

            # 권한 검사
            result = manager.check(context)

            if result.denied:
                raise PermissionDeniedError(result.reason)

            # 권한 통과 - 원래 함수 실행
            return await func(*args, **kwargs)

        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            # PermissionManager 가져오기
            manager = kwargs.get(manager_param)
            if not manager:
                raise ValueError(f"'{manager_param}' parameter is required but not provided")

            if not isinstance(manager, PermissionManager):
                raise ValueError(f"'{manager_param}' must be a PermissionManager instance")

            # 리소스 정보 가져오기
            resource = None
            if resource_param:
                resource = kwargs.get(resource_param)

            # 권한 컨텍스트 생성
            context = PermissionContext(permission_type=permission_type, resource=resource, action=func.__name__)

            # 권한 검사
            result = manager.check(context)

            if result.denied:
                raise PermissionDeniedError(result.reason)

            # 권한 통과 - 원래 함수 실행
            return func(*args, **kwargs)

        # async 함수인지 확인
        import inspect

        if inspect.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


# 편의 데코레이터들


def require_filesystem_read(resource_param: str = "path"):
    """파일시스템 읽기 권한 필요"""
    return require_permission(PermissionType.FILESYSTEM_READ, resource_param=resource_param)


def require_filesystem_write(resource_param: str = "path"):
    """파일시스템 쓰기 권한 필요"""
    return require_permission(PermissionType.FILESYSTEM_WRITE, resource_param=resource_param)


def require_network_https(resource_param: str = "url"):
    """HTTPS 네트워크 권한 필요"""
    return require_permission(PermissionType.NETWORK_HTTPS, resource_param=resource_param)


def require_subprocess():
    """서브프로세스 실행 권한 필요"""
    return require_permission(PermissionType.SUBPROCESS_SPAWN)


def require_llm_call():
    """LLM 호출 권한 필요"""
    return require_permission(PermissionType.LLM_CALL)


def require_tool_call(resource_param: str = "tool_name"):
    """도구 호출 권한 필요"""
    return require_permission(PermissionType.TOOL_CALL, resource_param=resource_param)
