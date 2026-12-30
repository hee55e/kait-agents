# 파일명: crud/crud_user_connector.py
# 사용자 커넥터 CRUD 작업

"""
UserConnector CRUD

토큰 저장/조회/삭제, 상태 관리 등을 담당.
ConnectorRegistry에서 호출됨.
"""

from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.utils.datetime_utils import get_utc_now
from kait_os_main.utils.logger import get_logger

logger = get_logger("crud.user_connector")

_STATUS_MESSAGE_UNSET = object()


async def create_connector(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    connector_type: str,
    display_name: str,
    *,
    description: str | None = None,
    icon_url: str | None = None,
    encrypted_credentials: str | None = None,
    config: dict | None = None,
    expires_at: datetime | None = None,
) -> UserConnector:
    """
    커넥터 연결 생성

    Raises:
        ValueError: 동일한 connector_id가 이미 존재하는 경우
    """
    connector = UserConnector(
        user_id=user_id,
        connector_id=connector_id,
        connector_type=connector_type,
        display_name=display_name,
        description=description,
        icon_url=icon_url,
        status="connected",
        encrypted_credentials=encrypted_credentials,
        config=config or {},
        expires_at=expires_at,
    )

    db.add(connector)

    try:
        await db.flush()
        await db.refresh(connector)
        logger.info(f"Created connector: {connector_id} for user {str(user_id)[:8]}...")
        return connector
    except IntegrityError as e:
        if "uq_user_connectors" in str(e):
            raise ValueError(f"Connector '{connector_id}' already exists for this user") from e
        raise


async def get_connector(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
) -> UserConnector | None:
    """connector_id로 커넥터 조회"""
    query = select(UserConnector).where(
        and_(
            UserConnector.user_id == user_id,
            UserConnector.connector_id == connector_id,
        )
    )
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_connector_by_instance_id(
    db: AsyncSession,
    user_id: UUID,
    connector_instance_id: UUID,
) -> UserConnector | None:
    """connector_instance_id로 커넥터 조회"""
    query = select(UserConnector).where(
        and_(
            UserConnector.user_id == user_id,
            UserConnector.connector_instance_id == connector_instance_id,
        )
    )
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_user_connectors(
    db: AsyncSession,
    user_id: UUID,
    *,
    status: str | None = None,
    connector_type: str | None = None,
) -> list[UserConnector]:
    """사용자의 모든 커넥터 조회"""
    query = select(UserConnector).where(UserConnector.user_id == user_id)

    if status:
        query = query.where(UserConnector.status == status)
    if connector_type:
        query = query.where(UserConnector.connector_type == connector_type)

    query = query.order_by(UserConnector.created_at.desc())

    result = await db.execute(query)
    return list(result.scalars().all())


async def update_connector(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    *,
    encrypted_credentials: str | None = None,
    status: str | None = None,
    status_message: str | None | object = _STATUS_MESSAGE_UNSET,
    expires_at: datetime | None = None,
    last_refreshed_at: datetime | None = None,
    last_used_at: datetime | None = None,
    config: dict | None = None,
    display_name: str | None = None,
    description: str | None = None,
    icon_url: str | None = None,
) -> UserConnector | None:
    """커넥터 정보 업데이트"""
    connector = await get_connector(db, user_id, connector_id)
    if not connector:
        return None

    if encrypted_credentials is not None:
        connector.encrypted_credentials = encrypted_credentials
    if status is not None:
        connector.status = status
    if status_message is not _STATUS_MESSAGE_UNSET:
        connector.status_message = cast(str | None, status_message)
    if expires_at is not None:
        connector.expires_at = expires_at
    if last_refreshed_at is not None:
        connector.last_refreshed_at = last_refreshed_at
    if last_used_at is not None:
        connector.last_used_at = last_used_at
    if config is not None:
        connector.config = config
    if display_name is not None:
        connector.display_name = display_name
    if description is not None:
        connector.description = description
    if icon_url is not None:
        connector.icon_url = icon_url

    await db.flush()
    await db.refresh(connector)

    logger.info(f"Updated connector: {connector_id} for user {str(user_id)[:8]}...")
    return connector


async def delete_connector(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
) -> bool:
    """커넥터 삭제"""
    connector = await get_connector(db, user_id, connector_id)
    if not connector:
        return False

    await db.delete(connector)
    await db.flush()

    logger.info(f"Deleted connector: {connector_id} for user {str(user_id)[:8]}...")
    return True


async def get_expiring_connectors(
    db: AsyncSession,
    within_minutes: int = 10,
    *,
    within_seconds: int | None = None,
) -> list[UserConnector]:
    """
    곧 만료되는 커넥터 목록 조회
    (토큰 자동 갱신 스케줄러용)

    ``within_seconds``가 주어지면 connector manifest의 세밀한 refresh buffer를
    보존하고, 없으면 기존 minutes 계약을 유지한다.
    """
    if within_seconds is None:
        threshold_delta = timedelta(minutes=within_minutes)
    else:
        threshold_delta = timedelta(seconds=max(0, int(within_seconds)))
    threshold = get_utc_now() + threshold_delta

    query = select(UserConnector).where(
        and_(
            UserConnector.status == "connected",
            UserConnector.expires_at.isnot(None),
            UserConnector.expires_at <= threshold,
        )
    )

    result = await db.execute(query)
    return list(result.scalars().all())


async def mark_connector_expired(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    error_message: str | None = None,
) -> UserConnector | None:
    """커넥터를 만료 상태로 표시"""
    return await update_connector(
        db,
        user_id,
        connector_id,
        status="expired",
        status_message=error_message or "Token expired",
    )


async def mark_connector_error(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    error_message: str,
) -> UserConnector | None:
    """커넥터를 오류 상태로 표시"""
    return await update_connector(
        db,
        user_id,
        connector_id,
        status="error",
        status_message=error_message,
    )


async def update_last_used(
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
) -> None:
    """마지막 사용 시간 업데이트 (경량 쿼리)"""
    await db.execute(
        update(UserConnector)
        .where(
            and_(
                UserConnector.user_id == user_id,
                UserConnector.connector_id == connector_id,
            )
        )
        .values(last_used_at=get_utc_now())
    )
    # flush 없이 바로 반환 (성능 최적화)
