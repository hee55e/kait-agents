"""공용 리소스 접근 유틸리티.

라우터/서비스 양쪽에서 동일한 리소스 조회/권한 검증 계약을 재사용하기 위한 SSOT 모듈.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar
from uuid import UUID

from fastapi import HTTPException, status

T = TypeVar("T")


async def get_or_404(
    crud_func: Callable[..., Awaitable[T | None]],
    *args,
    detail: str = "리소스를 찾을 수 없습니다.",
    **kwargs,
) -> T:
    """CRUD 함수로 리소스를 조회하고, 없으면 HTTP 404를 발생시킨다."""
    result = await crud_func(*args, **kwargs)
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    return result


def verify_ownership(
    resource: Any,
    user_id: UUID,
    resource_name: str = "리소스",
    user_id_field: str = "user_id",
) -> None:
    """리소스 소유권을 검증하고 위반 시 HTTP 예외를 발생시킨다."""
    resource_user_id = getattr(resource, user_id_field, None)
    if resource_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{resource_name}에 소유자 정보가 없습니다.",
        )

    if resource_user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"이 {resource_name}에 접근할 권한이 없습니다.",
        )


async def get_owned_resource(
    crud_func: Callable[..., Awaitable[T | None]],
    user_id: UUID,
    resource_name: str = "리소스",
    user_id_field: str = "user_id",
    *args,
    **kwargs,
) -> T:
    """리소스 조회 + 소유권 검증을 한번에 수행한다."""
    result = await get_or_404(crud_func, *args, detail=f"{resource_name}를 찾을 수 없습니다.", **kwargs)
    verify_ownership(result, user_id, resource_name, user_id_field)
    return result


def verify_system_or_user_access(
    resource: Any,
    user_id: UUID,
    resource_name: str = "리소스",
    allow_modify: bool = False,
    user_id_field: str = "user_id",
) -> None:
    """시스템 리소스 또는 사용자 리소스 접근권을 검증한다."""
    resource_user_id = getattr(resource, user_id_field, None)

    if resource_user_id is None:
        if allow_modify:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"시스템 {resource_name}은(는) 수정/삭제할 수 없습니다.",
            )
        return

    if resource_user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"이 {resource_name}에 접근할 권한이 없습니다.",
        )
