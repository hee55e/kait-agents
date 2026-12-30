"""
KAIT SDK Admin Models - System administration and monitoring
"""

from typing import Any

from pydantic import BaseModel


class OrchestratorStats(BaseModel):
    """Orchestrator 캐시 통계"""

    cached_instances: int
    max_instances: int
    hit_rate: float | None = None
    miss_rate: float | None = None


class ProcessMemoryInfo(BaseModel):
    """프로세스 메모리 정보"""

    rss_mb: float
    vms_mb: float
    percent: float


class SystemMemoryInfo(BaseModel):
    """시스템 메모리 정보"""

    total_mb: float
    available_mb: float
    percent_used: float


class OrchestratorCacheInfo(BaseModel):
    """Orchestrator 캐시 정보"""

    cached_instances: int
    max_instances: int
    estimated_memory_mb: float


class PythonInfo(BaseModel):
    """Python 런타임 정보"""

    version: str
    gc_enabled: bool


class MemoryHealth(BaseModel):
    """메모리 건강 상태"""

    process_memory: ProcessMemoryInfo
    system_memory: SystemMemoryInfo
    orchestrator_cache: OrchestratorCacheInfo
    python_info: PythonInfo


class MemoryStats(BaseModel):
    """메모리 사용 통계"""

    mode: str  # "lazy", "eager", "unknown"
    stats: dict[str, Any] | None = None
    message: str | None = None


class AdminResponse(BaseModel):
    """관리자 API 응답"""

    status: str
    message: str | None = None
    data: dict[str, Any] | None = None
