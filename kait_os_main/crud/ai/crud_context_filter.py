# 파일명: crud/crud_context_filter.py

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.db_models.context_filter import ContextFilter
from kait_os_main.schemas.context_filter import ContextFilterCreate, ContextFilterUpdate


async def get_filter(db: AsyncSession, filter_id: UUID) -> ContextFilter | None:
    result = await db.execute(select(ContextFilter).where(ContextFilter.filter_id == filter_id))
    return result.scalar_one_or_none()


async def get_filter_by_name(db: AsyncSession, name: str) -> ContextFilter | None:
    result = await db.execute(select(ContextFilter).where(ContextFilter.name == name))
    return result.scalar_one_or_none()


async def list_filters(db: AsyncSession, user_id: UUID | None = None) -> list[ContextFilter]:
    """사용자별 필터 및 시스템 기본 필터를 조회합니다."""
    query = select(ContextFilter)
    if user_id is not None:
        query = query.where((ContextFilter.user_id == user_id) | (ContextFilter.user_id == None))
    result = await db.execute(query)
    return result.scalars().all()


async def create_filter(db: AsyncSession, user_id: UUID, filter_data: ContextFilterCreate) -> ContextFilter:
    # user_id는 URL 파라미터로 받으므로 exclude하여 명시적으로 설정
    data = filter_data.model_dump(exclude={"user_id"})

    db_filter = ContextFilter(**data, user_id=user_id)
    db.add(db_filter)
    await db.flush()
    await db.refresh(db_filter)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_filter


# 선택적: 업데이트/삭제 (향후 필요 시 확장)
async def update_filter(db: AsyncSession, filter_id: UUID, filter_data: ContextFilterUpdate) -> ContextFilter | None:
    result = await db.execute(select(ContextFilter).where(ContextFilter.filter_id == filter_id))
    db_filter = result.scalar_one_or_none()
    if not db_filter:
        return None
    for key, value in filter_data.model_dump().items():
        setattr(db_filter, key, value)
    await db.flush()
    await db.refresh(db_filter)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_filter


async def delete_filter(db: AsyncSession, filter_id: UUID) -> bool:
    result = await db.execute(select(ContextFilter).where(ContextFilter.filter_id == filter_id))
    db_filter = result.scalar_one_or_none()
    if not db_filter:
        return False
    await db.delete(db_filter)
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback
    return True


async def get_filters_bulk(db: AsyncSession, filter_ids: list[UUID]) -> list[ContextFilter]:
    """
    여러 필터를 한 번에 조회 (N+1 쿼리 문제 해결)

    Args:
        db: AsyncSession
        filter_ids: 조회할 필터 ID 리스트

    Returns:
        List[ContextFilter]: 조회된 필터 리스트 (존재하는 필터만 반환)
    """
    if not filter_ids:
        return []

    result = await db.execute(select(ContextFilter).where(ContextFilter.filter_id.in_(filter_ids)))
    return result.scalars().all()
