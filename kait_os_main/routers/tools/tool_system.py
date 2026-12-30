"""
Tool System Status Router
도구 시스템 상태 확인 API
"""

from typing import Any

from fastapi import APIRouter, Depends

from kait_os_main.schemas.user import User
from kait_os_main.services.system.authn import get_current_active_user

from kait_os_main.tools.tool_visibility import is_public_tool_manual, is_public_tool_metadata

router = APIRouter(prefix="/tool-system")


@router.get("/status", response_model=dict[str, Any])
async def get_tool_system_status(current_user: User = Depends(get_current_active_user)) -> dict[str, Any]:
    """
    도구 시스템 상태 확인

    Returns:
        도구 시스템 정보 (모드, 로드된 도구 수, 메모리 사용량 등)
    """
    from kait_os_main.startup.tool_initialization import get_tool_system_info

    return get_tool_system_info()


@router.get("/tools", response_model=dict[str, Any])
async def list_available_tools(
    category: str = None, current_user: User = Depends(get_current_active_user)
) -> dict[str, Any]:
    """
    사용 가능한 도구 목록 조회

    Args:
        category: 카테고리별 필터링 (선택)

    Returns:
        도구 목록 (메타데이터만)
    """
    from kait_os_main.core.config_modules.lazy_loading import is_lazy_loading_enabled

    tools = []

    if is_lazy_loading_enabled():
        from kait_os_main.tools.tool_registry import lazy_registry

        if lazy_registry:
            for name, metadata in lazy_registry.metadata_registry.items():

                if not is_public_tool_metadata(metadata):
                    continue
                if category and metadata.category != category:
                    continue
                tools.append(
                    {
                        "name": name,
                        "description": metadata.description,
                        "category": metadata.category,
                        "is_loaded": metadata.is_loaded,
                    }
                )
    else:
        from kait_os_main.tools.tool_registry import utcp_manuals

        for name, manual in utcp_manuals.items():

            if not is_public_tool_manual(manual):
                continue
            if category and manual.get("_category") != category:
                continue
            tools.append(
                {
                    "name": name,
                    "description": manual.get("description", ""),
                    "category": manual.get("_category"),
                    "is_loaded": True,  # Eager loading이므로 항상 로드됨
                }
            )

    return {"total": len(tools), "tools": tools, "mode": "lazy" if is_lazy_loading_enabled() else "eager"}


@router.post("/preload/{tool_name}")
async def preload_tool(tool_name: str, current_user: User = Depends(get_current_active_user)) -> dict[str, Any]:
    """
    특정 도구를 미리 로드 (Lazy loading 모드에서만)

    Args:
        tool_name: 로드할 도구 이름

    Returns:
        로드 결과
    """
    from kait_os_main.core.config_modules.lazy_loading import is_lazy_loading_enabled

    if not is_lazy_loading_enabled():
        return {"success": False, "message": "Preloading is only available in lazy loading mode"}

    from kait_os_main.tools.tool_registry import lazy_registry

    if not lazy_registry:
        return {"success": False, "message": "Lazy registry not available"}

    implementation = lazy_registry.load_implementation(tool_name)
    if implementation and not is_public_tool_manual(implementation):
        return {"success": False, "message": f"Tool '{tool_name}' is internal-only"}
    if implementation:
        return {
            "success": True,
            "message": f"Tool '{tool_name}' loaded successfully",
            "tool": {"name": implementation.get("name"), "description": implementation.get("description")},
        }
    else:
        return {"success": False, "message": f"Tool '{tool_name}' not found"}


@router.get("/memory-stats")
async def get_memory_stats(current_user: User = Depends(get_current_active_user)) -> dict[str, Any]:
    """
    메모리 사용 통계 (Lazy loading 모드에서만)

    Returns:
        메모리 사용 정보
    """
    from kait_os_main.core.config_modules.lazy_loading import is_lazy_loading_enabled

    if not is_lazy_loading_enabled():
        return {"mode": "eager", "message": "All tools loaded in memory"}

    from kait_os_main.tools.tool_registry import lazy_registry

    if lazy_registry:
        return {"mode": "lazy", "stats": lazy_registry.get_memory_usage()}

    return {"mode": "unknown", "message": "Unable to get memory stats"}
