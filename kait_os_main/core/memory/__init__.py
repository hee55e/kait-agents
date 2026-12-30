"""
KAIT Memory System - Logic RAG (로직 검색/추천 시스템)

이 모듈은 MEMORY_ENABLED=true일 때만 활성화되는 선택적 기능입니다.
AI Instance, ProcessorUnit, 실행 로그를 벡터화하여 검색/추천합니다.

Usage:
    from kait_os_main.core.memory.embedding import TextGenerator, VectorService
    from kait_os_main.core.memory.store import ChromaStore

Components:
    - embedding/: JSON → 텍스트 → 벡터 변환
    - store/: ChromaDB 벡터 저장소
    - schemas/: 데이터 모델

Note:
    chromadb 패키지가 필요합니다: pip install chromadb
"""

from kait_os_main.core.config import Config

# 선택적 기능 - MEMORY_ENABLED가 true일 때만 로드
_initialized = False


def is_enabled() -> bool:
    """Memory System 활성화 여부"""
    return Config.MEMORY_ENABLED


def ensure_dependencies():
    """필수 의존성 확인"""
    if not Config.MEMORY_ENABLED:
        return True

    try:
        import chromadb  # noqa: F401

        return True
    except ImportError:
        raise ImportError("Memory System requires chromadb. Install with: pip install chromadb")


# Indexing hooks (안전하게 import - MEMORY_ENABLED=false여도 에러 없음)
from .indexing_hooks import (
    enqueue_ai_instance_indexing,
    enqueue_corpus_indexing,
    enqueue_execution_indexing,
    enqueue_processor_indexing,
)

__all__ = [
    "is_enabled",
    "ensure_dependencies",
    "enqueue_ai_instance_indexing",
    "enqueue_processor_indexing",
    "enqueue_execution_indexing",
    "enqueue_corpus_indexing",
]
