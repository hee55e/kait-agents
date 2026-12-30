# kait_os_main/routers/vfs.py
"""
Virtual File System (VFS) Router
AI Instance를 파일 시스템처럼 조작하는 API 엔드포인트
"""

from datetime import datetime
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.vfs.adapters.ai_vfs import AIVirtualFileSystem
from kait_os_main.core.vfs.interfaces.base import FileNode, FileType
from kait_os_main.crud.ai.crud_cognitive_architecture import get_ai_instance
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_owned_resource
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter(
    prefix="/vfs",
    responses={404: {"description": "Not found"}},
)


class VFSWriteRequest(BaseModel):
    path: str
    content: str


class FileNodeResponse(BaseModel):
    name: str
    path: str
    type: FileType
    size: int = 0
    modified_at: datetime | None = None
    metadata: dict | None = None

    model_config = ConfigDict(from_attributes=True)


async def get_vfs(
    ai_id: UUID, 
    db: AsyncSession = Depends(get_db), 
    current_user: User = Depends(get_current_active_user)
) -> AIVirtualFileSystem:
    """
    AI Instance ID로 VFS 어댑터를 생성하고, 소유권을 검증합니다.
    """
    # 소유권 검증 (dependencies.py 활용)
    await get_owned_resource(
        get_ai_instance,
        user_id=current_user.user_id,
        resource_name="AI Instance",
        db=db,
        ai_instance_id=ai_id
    )
    
    # VFS 어댑터 생성
    return AIVirtualFileSystem(db, ai_id, current_user.user_id)


@router.get("/{ai_id}/ls", response_model=List[FileNodeResponse])
async def list_directory(
    path: str = Query(..., description="조회할 경로 (예: /processors)"),
    vfs: AIVirtualFileSystem = Depends(get_vfs)
):
    """
    가상 디렉토리 목록 조회
    """
    try:
        nodes = await vfs.list_dir(path)
        return [FileNodeResponse.model_validate(node) for node in nodes]
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Directory not found: {path}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{ai_id}/read")
async def read_file(
    path: str = Query(..., description="읽을 파일 경로 (예: /manifest.json)"),
    vfs: AIVirtualFileSystem = Depends(get_vfs)
):
    """
    가상 파일 내용 읽기
    """
    try:
        content = await vfs.read_file(path)
        return {"content": content, "path": path}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{ai_id}/write")
async def write_file(
    request: VFSWriteRequest,
    vfs: AIVirtualFileSystem = Depends(get_vfs)
):
    """
    가상 파일 내용 쓰기 (DB 업데이트 트리거)
    """
    try:
        success = await vfs.write_file(request.path, request.content)
        if not success:
            raise HTTPException(status_code=400, detail="Write operation failed")
        return {"success": True, "path": request.path}
    except ValueError as e:
        # JSON/YAML 파싱 에러 등
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"File not found: {request.path}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
