"""
Core Orchestration Module
파이프라인 실행과 프로세서 체인 관리를 담당하는 오케스트레이션 엔진
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .pipeline_orchestrator import CognitiveOrchestratorService as CognitiveOrchestratorService

__all__ = [
    "CognitiveOrchestratorService",
]


def __getattr__(name: str) -> Any:
    if name == "CognitiveOrchestratorService":
        from .pipeline_orchestrator import CognitiveOrchestratorService

        return CognitiveOrchestratorService
    raise AttributeError(name)
