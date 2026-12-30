"""
Tool System Initialization
도구 시스템 초기화 - Lazy Loading 지원
"""

import logging
import time

from kait_os_main.core.config_modules.lazy_loading import get_preload_tools, is_lazy_loading_enabled

logger = logging.getLogger(__name__)


def prewarm_handler_registry() -> int:
    """Initialize handler discovery after plugin path injection, before first graph turn."""
    from kait_os_main.tools.handlers.registry import get_handler_registry

    snapshot = get_handler_registry().create_snapshot()
    return len(snapshot.list_provider_types())


def initialize_tool_system():
    """
    도구 시스템 초기화

    애플리케이션 시작 시 호출되어야 함
    """
    start_time = time.time()
    handler_count = prewarm_handler_registry()
    logger.info("Prewarmed %s handler type(s) before graph execution", handler_count)

    if is_lazy_loading_enabled():
        logger.info("=" * 50)
        logger.info("🚀 Initializing Tool System with LAZY LOADING")
        logger.info("=" * 50)

        # Lazy registry 초기화
        from kait_os_main.tools.tool_registry import lazy_registry, load_utcp_manuals_from_disk, utcp_manuals

        if lazy_registry is not None:
            # UTCP 전체 계약을 단일 경로로 맞춰 확장/Direct 변경도 즉시 반영.
            load_utcp_manuals_from_disk()
            count = len(utcp_manuals)


            # 자주 사용되는 도구 프리로드 (선택적)
            preload_list = get_preload_tools()
            if preload_list:
                logger.info(f"Pre-loading frequently used tools: {preload_list}")
                for tool_name in preload_list:
                    lazy_registry.load_implementation(tool_name)

            # 메모리 사용량 출력
            stats = lazy_registry.get_memory_usage()
            logger.info("📊 Memory Usage Stats:")
            logger.info(f"  - Metadata loaded: {stats['metadata_count']} tools")
            logger.info(f"  - Implementations cached: {stats['loaded_implementations']}")
            logger.info(f"  - Memory saved: {stats['memory_saved']}")

            elapsed = time.time() - start_time
            logger.info(f"✅ Tool system initialized in {elapsed:.2f} seconds")
            logger.info(f"   {count} tools available (metadata)")

            return count
        else:
            logger.warning("⚠️ Lazy registry not available, falling back to eager loading")

    # Eager loading (기존 방식)
    logger.info("=" * 50)
    logger.info("📦 Initializing Tool System with EAGER LOADING")
    logger.info("=" * 50)

    from kait_os_main.tools.tool_registry import load_utcp_manuals_from_disk, utcp_manuals

    # import-time side effect 제거 이후, eager 모드도 startup 경로에서 명시 로드한다.
    load_utcp_manuals_from_disk()

    elapsed = time.time() - start_time
    count = len(utcp_manuals)
    logger.info(f"✅ Tool system initialized in {elapsed:.2f} seconds")
    logger.info(f"   {count} tools loaded into memory")

    return count


def get_tool_system_info():
    """도구 시스템 정보 반환"""
    info = {"mode": "lazy" if is_lazy_loading_enabled() else "eager", "tools_available": 0, "memory_usage": {}}

    if is_lazy_loading_enabled():
        from kait_os_main.tools.tool_registry import lazy_registry

        if lazy_registry is not None:
            info["tools_available"] = len(lazy_registry.metadata_registry)
            info["memory_usage"] = lazy_registry.get_memory_usage()
    else:
        from kait_os_main.tools.tool_registry import utcp_manuals

        info["tools_available"] = len(utcp_manuals)
        info["memory_usage"] = {"all_loaded": True, "count": len(utcp_manuals)}

    return info


# FastAPI 앱 시작 시 호출
def on_startup():
    """FastAPI startup event handler"""
    initialize_tool_system()


# 환경변수 설정 예시
"""
# .env 파일에 추가:

# Lazy Loading 활성화 (기본: true)
USE_LAZY_LOADING=true

# 프리로드할 도구 (쉼표로 구분)
LAZY_PRELOAD_TOOLS=workspace.create_item,workspace.list_items,web_search

# 메모리 임계값 (MB)
LAZY_MEMORY_THRESHOLD=500

# 메타데이터 캐시 TTL (초)
LAZY_METADATA_CACHE_TTL=3600
"""
