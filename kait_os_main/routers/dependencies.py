"""
Common dependencies for FastAPI routers
공통 의존성 (세션 검증, 권한 체크 등)

=== 추상화 유틸리티 ===
- get_or_404: 리소스 조회 + 404 처리
- verify_ownership: 소유권 검증 + 403 처리
- get_owned_resource: 조회 + 소유권 검증 통합
"""

from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.resource_access import get_or_404
from kait_os_main.core.common.resource_access import get_owned_resource
from kait_os_main.core.common.resource_access import verify_ownership
from kait_os_main.core.common.resource_access import verify_system_or_user_access
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user

# ============================================================
# Generic Resource Utilities
# ============================================================


# ============================================================
# Legacy Session-specific Dependencies (기존 호환성 유지)
# ============================================================


async def verify_session_ownership(
    session_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
) -> tuple[UUID, User]:
    """
    세션 소유권을 검증하는 재사용 가능한 의존성

    Args:
        session_id: 검증할 세션 ID
        db: 데이터베이스 세션
        current_user: 현재 로그인한 사용자

    Returns:
        (session_id, current_user) 튜플

    Raises:
        HTTPException: 세션이 존재하지 않거나 권한이 없는 경우
    """
    session = await crud_chat_session.get_session(db, session_id)

    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"세션 {session_id}를 찾을 수 없습니다.")

    if session.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="해당 세션에 대한 권한이 없습니다.")

    return session_id, current_user


async def require_admin(current_user: User = Depends(get_current_active_user)) -> User:
    """
    관리자 권한을 요구하는 의존성

    Args:
        current_user: 현재 로그인한 사용자

    Returns:
        검증된 관리자 사용자

    Raises:
        HTTPException: 관리자 권한이 없는 경우
    """
    if not current_user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="관리자 권한이 필요합니다.")

    return current_user
