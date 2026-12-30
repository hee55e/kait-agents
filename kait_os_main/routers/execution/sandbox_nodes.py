# 파일명: routers/sandbox_nodes.py

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.execution import crud_sandbox_node
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_or_404, verify_system_or_user_access
from kait_os_main.schemas.sandbox_node import SandboxNode, SandboxNodeCreate, SandboxNodeUpdate
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


@router.post("/", response_model=SandboxNode, status_code=status.HTTP_201_CREATED)
async def create_new_sandbox_node(
    node_data: SandboxNodeCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """사용자 정의 샌드박스 노드를 생성합니다."""
    try:
        # 이름 중복 확인
        existing = await crud_sandbox_node.get_sandbox_node_by_name(db=db, name=node_data.name)
        if existing:
            raise HTTPException(status_code=400, detail=f"Sandbox node with name '{node_data.name}' already exists")

        # Config 유효성 검증
        config = node_data.config
        implementation = config.get("implementation", {})

        if implementation.get("type") != "python":
            raise HTTPException(status_code=400, detail="Only 'python' implementation type is supported")

        if not implementation.get("code"):
            raise HTTPException(status_code=400, detail="Implementation code is required")

        new_node = await crud_sandbox_node.create_sandbox_node(db=db, user_id=current_user.user_id, node_data=node_data)
        await db.commit()
        return new_node

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=f"샌드박스 노드 생성 실패: {str(e)}")


@router.get("/", response_model=list[SandboxNode])
async def get_available_sandbox_nodes(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """사용 가능한 모든 샌드박스 노드(내 노드 + 시스템 기본 노드) 목록을 조회합니다."""
    try:
        return await crud_sandbox_node.list_sandbox_nodes(db=db, user_id=current_user.user_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"샌드박스 노드 조회 실패: {str(e)}")


@router.get("/{sandbox_node_id}", response_model=SandboxNode)
async def get_sandbox_node_detail(
    sandbox_node_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 샌드박스 노드의 상세 정보를 조회합니다."""
    db_node = await get_or_404(
        crud_sandbox_node.get_sandbox_node,
        db=db,
        sandbox_node_id=sandbox_node_id,
        detail="샌드박스 노드를 찾을 수 없습니다.",
    )
    verify_system_or_user_access(db_node, current_user.user_id, "샌드박스 노드")
    return db_node


@router.put("/{sandbox_node_id}", response_model=SandboxNode)
async def update_sandbox_node(
    sandbox_node_id: UUID,
    node_update: SandboxNodeUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """특정 샌드박스 노드를 업데이트합니다. (자신이 생성한 노드만 수정 가능)"""
    db_node = await get_or_404(
        crud_sandbox_node.get_sandbox_node,
        db=db,
        sandbox_node_id=sandbox_node_id,
        detail="샌드박스 노드를 찾을 수 없습니다.",
    )
    verify_system_or_user_access(db_node, current_user.user_id, "샌드박스 노드", allow_modify=True)

    # Config 유효성 검증
    config = node_update.config
    implementation = config.get("implementation", {})

    if implementation.get("type") != "python":
        raise HTTPException(status_code=400, detail="Only 'python' implementation type is supported")

    if not implementation.get("code"):
        raise HTTPException(status_code=400, detail="Implementation code is required")

    updated_node = await crud_sandbox_node.update_sandbox_node(
        db=db, sandbox_node_id=sandbox_node_id, node_data=node_update
    )
    if not updated_node:
        raise HTTPException(status_code=500, detail="샌드박스 노드 업데이트에 실패했습니다.")

    await db.commit()
    return updated_node


@router.delete("/{sandbox_node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_sandbox_node(
    sandbox_node_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 샌드박스 노드를 삭제합니다. (자신이 생성한 노드만 삭제 가능)"""
    db_node = await get_or_404(
        crud_sandbox_node.get_sandbox_node,
        db=db,
        sandbox_node_id=sandbox_node_id,
        detail="샌드박스 노드를 찾을 수 없습니다.",
    )
    verify_system_or_user_access(db_node, current_user.user_id, "샌드박스 노드", allow_modify=True)

    success = await crud_sandbox_node.delete_sandbox_node(db=db, sandbox_node_id=sandbox_node_id)
    if not success:
        raise HTTPException(status_code=500, detail="샌드박스 노드 삭제에 실패했습니다.")

    await db.commit()
    return None
