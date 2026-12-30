"""Shared service instances for image manager routers.

Import 시점에 Service를 즉시 생성하면 startup 이전(core runtime port 미등록) 상태에서
모듈 import만으로 실패할 수 있으므로, 실제 사용 시점에 지연 생성한다.
"""

from __future__ import annotations

from typing import Any, Callable

from .services import AIContentService, SearchService, StorageService

_search_service: SearchService | None = None
_storage_service: StorageService | None = None
_ai_content_service: AIContentService | None = None


class _LazyServiceProxy:
    """기존 `storage_service.method()` 호출 형태를 유지하는 지연 프록시."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._instance: Any | None = None

    def _get_instance(self) -> Any:
        if self._instance is None:
            self._instance = self._factory()
        return self._instance

    def __getattr__(self, item: str) -> Any:
        return getattr(self._get_instance(), item)


def get_search_service() -> SearchService:
    global _search_service
    if _search_service is None:
        _search_service = SearchService()
    return _search_service


def get_storage_service() -> StorageService:
    global _storage_service
    if _storage_service is None:
        _storage_service = StorageService()
    return _storage_service


def get_ai_content_service() -> AIContentService:
    global _ai_content_service
    if _ai_content_service is None:
        _ai_content_service = AIContentService()
    return _ai_content_service


search_service = _LazyServiceProxy(get_search_service)
storage_service = _LazyServiceProxy(get_storage_service)
ai_content_service = _LazyServiceProxy(get_ai_content_service)

__all__ = [
    "search_service",
    "storage_service",
    "ai_content_service",
    "get_search_service",
    "get_storage_service",
    "get_ai_content_service",
]
