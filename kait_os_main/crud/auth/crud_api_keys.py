# 파일명: crud/crud_api_keys.py
"""
API 키 CRUD 작업

OpenAI API 호환을 위한 API 키 생성, 검증, 관리 기능
"""

import hashlib
import secrets
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.api_keys import UserAPIKey
from kait_os_main.db_models.user import User


def generate_api_key(prefix: str = "kait_dev") -> str:
    """
    안전한 API 키 생성

    Args:
        prefix: 키 접두사 ("kait_dev" 또는 "kait_live")

    Returns:
        생성된 API 키 (예: "kait_dev_abc123xyz...")
    """
    # URL-safe base64 인코딩 (43자)
    key_suffix = secrets.token_urlsafe(32)

    return f"{prefix}_{key_suffix}"


def hash_api_key(api_key: str) -> str:
    """
    API 키를 SHA-256으로 해시

    bcrypt는 느리므로 API 키 검증에는 SHA-256 사용
    (API 키는 이미 충분히 강력한 랜덤 값이므로)
    """
    return hashlib.sha256(api_key.encode()).hexdigest()


async def create_api_key(
    db: AsyncSession,
    user_id: UUID,
    name: str,
    description: str | None = None,
    is_dev: bool = True,
    scopes: list[str] | None = None,
) -> tuple[UserAPIKey, str]:
    """
    새 API 키 생성

    Args:
        db: 데이터베이스 세션
        user_id: 사용자 ID
        name: API 키 이름 (예: "Cursor Integration")
        description: 설명
        is_dev: 개발 키 여부 (True면 kait_dev_, False면 kait_live_)
        scopes: 권한 범위 (선택)

    Returns:
        (UserAPIKey 객체, 원본 API 키 문자열)
        ⚠️ 원본 키는 이 시점에만 반환됩니다!
    """
    # 키 생성
    prefix = "kait_dev" if is_dev else "kait_live"
    raw_key = generate_api_key(prefix)
    key_hash = hash_api_key(raw_key)

    # DB 저장
    api_key = UserAPIKey(
        user_id=user_id,
        key_prefix=prefix,
        key_hash=key_hash,
        name=name,
        description=description,
        scopes=scopes,
        created_at=datetime.utcnow(),
    )

    db.add(api_key)
    await db.flush()
    await db.refresh(api_key)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback

    return api_key, raw_key


async def verify_api_key(db: AsyncSession, raw_key: str) -> User | None:
    """
    API 키 검증 및 사용자 반환

    Args:
        db: 데이터베이스 세션
        raw_key: 원본 API 키 (예: "kait_dev_abc123...")

    Returns:
        User 객체 (키가 유효하면) 또는 None
    """
    # 형식 검증
    if not raw_key.startswith(("kait_dev_", "kait_live_")):
        return None

    # prefix 추출
    prefix = raw_key.split("_", 2)[0] + "_" + raw_key.split("_", 2)[1]  # "kait_dev" or "kait_live"

    # 해시 계산
    key_hash = hash_api_key(raw_key)

    # DB 조회
    stmt = select(UserAPIKey).where(
        UserAPIKey.key_prefix == prefix, UserAPIKey.key_hash == key_hash, UserAPIKey.is_active == True
    )
    result = await db.execute(stmt)
    api_key = result.scalar_one_or_none()

    if not api_key:
        return None

    # 사용 기록 업데이트
    api_key.last_used_at = datetime.utcnow()
    api_key.usage_count += 1
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback

    # 사용자 조회
    stmt = select(User).where(User.user_id == api_key.user_id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    return user


async def get_user_api_keys(db: AsyncSession, user_id: UUID, include_inactive: bool = False) -> list[UserAPIKey]:
    """
    사용자의 API 키 목록 조회

    Args:
        db: 데이터베이스 세션
        user_id: 사용자 ID
        include_inactive: 비활성화된 키도 포함할지 여부

    Returns:
        API 키 목록
    """
    stmt = select(UserAPIKey).where(UserAPIKey.user_id == user_id)

    if not include_inactive:
        stmt = stmt.where(UserAPIKey.is_active == True)

    stmt = stmt.order_by(UserAPIKey.created_at.desc())

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_api_key(db: AsyncSession, key_id: UUID) -> UserAPIKey | None:
    """
    특정 API 키 조회
    """
    stmt = select(UserAPIKey).where(UserAPIKey.key_id == key_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def revoke_api_key(db: AsyncSession, key_id: UUID, user_id: UUID | None = None) -> bool:
    """
    API 키 비활성화

    Args:
        db: 데이터베이스 세션
        key_id: API 키 ID
        user_id: 사용자 ID (권한 확인용, 선택)

    Returns:
        성공 여부
    """
    stmt = select(UserAPIKey).where(UserAPIKey.key_id == key_id)

    if user_id is not None:
        stmt = stmt.where(UserAPIKey.user_id == user_id)

    result = await db.execute(stmt)
    api_key = result.scalar_one_or_none()

    if not api_key:
        return False

    api_key.is_active = False
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback

    return True


async def delete_api_key(db: AsyncSession, key_id: UUID, user_id: UUID) -> bool:
    """
    API 키 완전 삭제 (물리적 삭제)

    보통은 revoke_api_key로 비활성화만 하는 것을 권장
    """
    stmt = select(UserAPIKey).where(UserAPIKey.key_id == key_id, UserAPIKey.user_id == user_id)
    result = await db.execute(stmt)
    api_key = result.scalar_one_or_none()

    if not api_key:
        return False

    await db.delete(api_key)
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback

    return True


async def update_api_key(
    db: AsyncSession,
    key_id: UUID,
    user_id: UUID,
    name: str | None = None,
    description: str | None = None,
    scopes: list[str] | None = None,
    is_active: bool | None = None,
) -> UserAPIKey | None:
    """
    API 키 메타데이터 업데이트
    """
    stmt = select(UserAPIKey).where(UserAPIKey.key_id == key_id, UserAPIKey.user_id == user_id)
    result = await db.execute(stmt)
    api_key = result.scalar_one_or_none()

    if not api_key:
        return None

    if name is not None:
        api_key.name = name
    if description is not None:
        api_key.description = description
    if scopes is not None:
        api_key.scopes = scopes
    if is_active is not None:
        api_key.is_active = is_active

    await db.flush()
    await db.refresh(api_key)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback

    return api_key
