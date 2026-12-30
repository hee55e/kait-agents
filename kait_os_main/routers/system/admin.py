# 파일명: routers/admin.py
"""
관리자용 API 엔드포인트
Orchestrator 캐시 관리 등의 기능 제공
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/admin")


@router.get("/orchestrator/stats", response_model=dict[str, Any])
async def get_orchestrator_stats(current_user: User = Depends(require_admin)):
    """
    Orchestrator 캐시 통계를 조회합니다.
    관리자 권한이 필요합니다.

    Returns:
        캐시 통계 정보
    """
    try:
        stats = OrchestratorManager.get_stats()
        return {"status": "success", "data": stats}
    except Exception as e:
        logger.error(f"Failed to get orchestrator stats: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to retrieve orchestrator statistics"
        )


@router.post("/orchestrator/invalidate/{ai_instance_id}")
async def invalidate_orchestrator(ai_instance_id: UUID, current_user: User = Depends(require_admin)):
    """
    특정 AI 인스턴스의 Orchestrator를 캐시에서 제거합니다.
    관리자 권한이 필요합니다.

    Args:
        ai_instance_id: AI 인스턴스 ID

    Returns:
        작업 결과
    """
    try:
        await OrchestratorManager.invalidate(ai_instance_id=ai_instance_id, user_id=current_user.user_id)

        logger.info(f"Orchestrator invalidated for AI {ai_instance_id} by user {current_user.user_id}")

        return {"status": "success", "message": f"Orchestrator cache invalidated for AI instance {ai_instance_id}"}
    except Exception as e:
        logger.error(f"Failed to invalidate orchestrator: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to invalidate orchestrator cache"
        )


@router.post("/orchestrator/clear-all")
async def clear_all_orchestrators(current_user: User = Depends(require_admin)):
    """
    모든 캐시된 Orchestrator를 제거합니다.
    관리자 권한이 필요합니다.

    Returns:
        작업 결과
    """
    try:
        await OrchestratorManager.clear_all()

        logger.info(f"All orchestrator caches cleared by user {current_user.user_id}")

        return {"status": "success", "message": "All orchestrator caches cleared successfully"}
    except Exception as e:
        logger.error(f"Failed to clear all orchestrators: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to clear orchestrator caches"
        )


@router.post("/tools/clear-cache")
async def clear_tool_cache(tool_name: str = None, current_user: User = Depends(require_admin)):
    """
    UTCP 도구 캐시를 초기화합니다.
    특정 도구명을 지정하거나 전체 캐시를 초기화할 수 있습니다.

    Args:
        tool_name: 특정 도구 이름 (없으면 전체 초기화)

    Returns:
        작업 결과
    """
    try:
        from kait_os_main.tools.tool_registry import get_lazy_registry

        lazy_registry = get_lazy_registry()
        if lazy_registry:
            if tool_name:
                # 특정 도구만 캐시에서 제거
                if tool_name in lazy_registry.implementation_cache:
                    del lazy_registry.implementation_cache[tool_name]
                    if hasattr(lazy_registry, "_cache_mtime") and tool_name in lazy_registry._cache_mtime:
                        del lazy_registry._cache_mtime[tool_name]
                    logger.info(f"Tool cache cleared for: {tool_name}")
                    return {"status": "success", "message": f"Cache cleared for tool: {tool_name}"}
                else:
                    return {"status": "success", "message": f"Tool not in cache: {tool_name}"}
            else:
                # 전체 캐시 초기화
                cache_count = len(lazy_registry.implementation_cache)
                lazy_registry.implementation_cache.clear()
                if hasattr(lazy_registry, "_cache_mtime"):
                    lazy_registry._cache_mtime.clear()
                logger.info(f"All tool caches cleared ({cache_count} tools)")
                return {"status": "success", "message": f"All tool caches cleared ({cache_count} tools)"}
        else:
            return {"status": "error", "message": "Lazy registry not available"}
    except Exception as e:
        logger.error(f"Failed to clear tool cache: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to clear tool cache: {str(e)}"
        )


@router.get("/health/memory")
async def get_memory_health(current_user: User = Depends(require_admin)):
    """
    메모리 사용량 및 건강 상태를 확인합니다.
    관리자 권한이 필요합니다.

    Returns:
        메모리 상태 정보
    """
    import sys

    import psutil

    try:
        process = psutil.Process()
        memory_info = process.memory_info()

        orchestrator_stats = OrchestratorManager.get_stats()

        return {
            "status": "success",
            "data": {
                "process_memory": {
                    "rss_mb": memory_info.rss / 1024 / 1024,
                    "vms_mb": memory_info.vms / 1024 / 1024,
                    "percent": process.memory_percent(),
                },
                "system_memory": {
                    "total_mb": psutil.virtual_memory().total / 1024 / 1024,
                    "available_mb": psutil.virtual_memory().available / 1024 / 1024,
                    "percent_used": psutil.virtual_memory().percent,
                },
                "orchestrator_cache": {
                    "cached_instances": orchestrator_stats["cached_instances"],
                    "max_instances": orchestrator_stats["max_instances"],
                    "estimated_memory_mb": orchestrator_stats["cached_instances"] * 10,  # 추정치
                },
                "python_info": {"version": sys.version, "gc_enabled": sys.flags.optimize <= 0},
            },
        }
    except Exception as e:
        logger.error(f"Failed to get memory health: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to retrieve memory health information"
        )
