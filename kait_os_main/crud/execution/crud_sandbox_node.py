# 파일명: crud/crud_sandbox_node.py

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.db_models.sandbox_node import SandboxNode
from kait_os_main.schemas.sandbox_node import SandboxNodeCreate, SandboxNodeUpdate


async def get_sandbox_node(db: AsyncSession, sandbox_node_id: UUID) -> SandboxNode | None:
    result = await db.execute(select(SandboxNode).where(SandboxNode.sandbox_node_id == sandbox_node_id))
    return result.scalar_one_or_none()


async def get_sandbox_node_by_name(db: AsyncSession, name: str) -> SandboxNode | None:
    result = await db.execute(select(SandboxNode).where(SandboxNode.name == name))
    return result.scalar_one_or_none()


async def get_sandbox_node_by_type(db: AsyncSession, node_type: str, user_id: UUID | None = None) -> SandboxNode | None:
    """
    노드 타입으로 샌드박스 노드 조회 (사용자별 또는 시스템 노드)

    Args:
        db: AsyncSession
        node_type: 노드 타입 (e.g., "sandbox_data_transformer")
        user_id: 사용자 ID (None이면 시스템 노드만 조회)

    Returns:
        Optional[SandboxNode]: 조회된 샌드박스 노드 (사용자 노드 우선, 없으면 시스템 노드)
    """
    query = select(SandboxNode).where(SandboxNode.node_type == node_type)

    if user_id is not None:
        # 사용자 노드 우선, 없으면 시스템 노드
        query = query.where((SandboxNode.user_id == user_id) | (SandboxNode.user_id == None))
        query = query.order_by(SandboxNode.user_id.desc().nullslast())  # user_id가 있는 것 우선
    else:
        # 시스템 노드만
        query = query.where(SandboxNode.user_id == None)

    result = await db.execute(query)
    return result.scalars().first()


async def list_sandbox_nodes(db: AsyncSession, user_id: UUID | None = None) -> list[SandboxNode]:
    """사용자별 샌드박스 노드 및 시스템 기본 노드를 조회합니다."""
    query = select(SandboxNode)
    if user_id is not None:
        query = query.where((SandboxNode.user_id == user_id) | (SandboxNode.user_id == None))
    result = await db.execute(query)
    return result.scalars().all()


async def create_sandbox_node(db: AsyncSession, user_id: UUID, node_data: SandboxNodeCreate) -> SandboxNode:
    # user_id는 URL 파라미터로 받으므로 exclude하여 명시적으로 설정
    data = node_data.model_dump(exclude={"user_id"})

    db_node = SandboxNode(**data, user_id=user_id)
    db.add(db_node)
    await db.flush()
    await db.refresh(db_node)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_node


async def update_sandbox_node(
    db: AsyncSession, sandbox_node_id: UUID, node_data: SandboxNodeUpdate
) -> SandboxNode | None:
    result = await db.execute(select(SandboxNode).where(SandboxNode.sandbox_node_id == sandbox_node_id))
    db_node = result.scalar_one_or_none()
    if not db_node:
        return None
    for key, value in node_data.model_dump().items():
        setattr(db_node, key, value)
    await db.flush()
    await db.refresh(db_node)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_node


async def delete_sandbox_node(db: AsyncSession, sandbox_node_id: UUID) -> bool:
    result = await db.execute(select(SandboxNode).where(SandboxNode.sandbox_node_id == sandbox_node_id))
    db_node = result.scalar_one_or_none()
    if not db_node:
        return False
    await db.delete(db_node)
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback
    return True


async def get_sandbox_nodes_bulk(db: AsyncSession, sandbox_node_ids: list[UUID]) -> list[SandboxNode]:
    """
    여러 샌드박스 노드를 한 번에 조회 (N+1 쿼리 문제 해결)

    Args:
        db: AsyncSession
        sandbox_node_ids: 조회할 샌드박스 노드 ID 리스트

    Returns:
        List[SandboxNode]: 조회된 샌드박스 노드 리스트 (존재하는 노드만 반환)
    """
    if not sandbox_node_ids:
        return []

    result = await db.execute(select(SandboxNode).where(SandboxNode.sandbox_node_id.in_(sandbox_node_ids)))
    return result.scalars().all()
