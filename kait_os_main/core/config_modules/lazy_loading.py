"""
Lazy Loading Configuration
런타임 동적 로딩 설정 관리
"""

import os

from kait_os_main.core.common.env_flags import is_truthy_env_var

# 환경변수로 제어
USE_LAZY_LOADING = is_truthy_env_var("USE_LAZY_LOADING", default="true")

# Lazy loading 관련 설정
LAZY_LOADING_CONFIG = {
    # 메타데이터 캐시 TTL (초)
    "metadata_cache_ttl": int(os.getenv("LAZY_METADATA_CACHE_TTL", "3600")),
    # 구현 캐시 최대 크기
    "max_implementation_cache": int(os.getenv("LAZY_MAX_CACHE", "100")),
    # 프리로드할 도구 (자주 사용되는 것들)
    "preload_tools": os.getenv("LAZY_PRELOAD_TOOLS", "").split(",") if os.getenv("LAZY_PRELOAD_TOOLS") else [],
    # 메모리 임계값 (MB) - 이 이상이면 캐시 정리
    "memory_threshold_mb": int(os.getenv("LAZY_MEMORY_THRESHOLD", "500")),
}


def is_lazy_loading_enabled() -> bool:
    """Lazy loading이 활성화되어 있는지 확인"""
    return USE_LAZY_LOADING


def get_preload_tools() -> list:
    """프리로드할 도구 목록 반환"""
    return LAZY_LOADING_CONFIG["preload_tools"]


def should_clear_cache(current_memory_mb: float) -> bool:
    """캐시를 정리해야 하는지 판단"""
    return current_memory_mb > LAZY_LOADING_CONFIG["memory_threshold_mb"]
