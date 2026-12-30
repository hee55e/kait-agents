"""Lazy registry access and plugin metadata extraction for plugins router."""

from __future__ import annotations

import logging
from typing import Any, Callable

from pydantic import BaseModel

logger = logging.getLogger(__name__)

# Cache for registries - initialized on first access
_registries_cache: dict[str, Any] = {}


class PluginInfo(BaseModel):
    """Plugin information model."""

    type_name: str
    display_name: str | None = None
    description: str | None = None
    version: str | None = None
    is_plugin: bool = False
    source_path: str | None = None
    category: str | None = None


def _lazy_get_registry(cache_key: str, display_name: str, builder: Callable[[], Any]) -> Any:
    if cache_key in _registries_cache:
        return _registries_cache[cache_key]

    try:
        registry = builder()
        _registries_cache[cache_key] = registry
        return registry
    except Exception as exc:
        logger.warning("%s not available: %s", display_name, exc)
        _registries_cache[cache_key] = None
        return None


def _get_handler_registry():
    return _lazy_get_registry(
        "handler",
        "HandlerRegistry",
        lambda: __import__(
            "kait_os_main.tools.handlers.registry", fromlist=["HandlerRegistry"]
        ).HandlerRegistry.get_instance(),
    )


def _get_direct_registry():
    return _lazy_get_registry(
        "direct",
        "DirectRegistry",
        lambda: __import__("kait_os_main.core.directs", fromlist=["DirectRegistry"]).DirectRegistry.get_instance(),
    )


def _get_filter_registry():
    return _lazy_get_registry(
        "filter",
        "FilterRegistry",
        lambda: __import__(
            "kait_os_main.core.context.filters.registry", fromlist=["FilterRegistry"]
        ).FilterRegistry.get_instance(),
    )


def _get_llm_provider_registry():
    return _lazy_get_registry(
        "llm_provider",
        "ProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.llm_direct.providers.registry", fromlist=["ProviderRegistry"]
        ).ProviderRegistry.get_instance(),
    )


def _get_embedding_provider_registry():
    return _lazy_get_registry(
        "embedding_provider",
        "EmbeddingProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.embedding_direct.registry", fromlist=["EmbeddingProviderRegistry"]
        ).EmbeddingProviderRegistry.get_instance(),
    )


def _get_rag_provider_registry():
    return _lazy_get_registry(
        "rag_provider",
        "RAGProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.rag_direct.registry", fromlist=["RAGProviderRegistry"]
        ).RAGProviderRegistry.get_instance(),
    )


def _get_stt_provider_registry():
    return _lazy_get_registry(
        "stt_provider",
        "STTProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.stt_direct.registry", fromlist=["STTProviderRegistry"]
        ).STTProviderRegistry.get_instance(),
    )


def _get_tts_provider_registry():
    return _lazy_get_registry(
        "tts_provider",
        "TTSProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.tts_direct.registry", fromlist=["TTSProviderRegistry"]
        ).TTSProviderRegistry.get_instance(),
    )


def _get_realtime_provider_registry():
    return _lazy_get_registry(
        "realtime_provider",
        "RealtimeProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.realtime_direct.registry", fromlist=["RealtimeProviderRegistry"]
        ).RealtimeProviderRegistry.get_instance(),
    )


def _get_music_generation_provider_registry():
    return _lazy_get_registry(
        "music_generation_provider",
        "MusicGenerationProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.music_generation_direct.registry", fromlist=["MusicGenerationProviderRegistry"]
        ).MusicGenerationProviderRegistry.get_instance(),
    )


def _get_ocr_provider_registry():
    return _lazy_get_registry(
        "ocr_provider",
        "OCRProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.ocr_direct.registry", fromlist=["OCRProviderRegistry"]
        ).OCRProviderRegistry.get_instance(),
    )


def _get_image_editing_registry():
    return _lazy_get_registry(
        "image_editing_provider",
        "ImageEditing ProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.image_editing_direct.factory", fromlist=["ProviderRegistry"]
        ).ProviderRegistry.get_instance(),
    )


def _get_storage_provider_registry():
    return _lazy_get_registry(
        "storage_provider",
        "StorageProviderRegistry",
        lambda: __import__(
            "kait_os_main.core.storage.registry", fromlist=["StorageProviderRegistry"]
        ).StorageProviderRegistry.get_instance(),
    )


def _get_input_parser_registry():
    return _lazy_get_registry(
        "input_parser",
        "InputParserRegistry",
        lambda: __import__("kait_os_main.core.input.registry", fromlist=["InputParserRegistry"]).InputParserRegistry.get_instance(),
    )


def _get_processor_type_registry():
    return _lazy_get_registry(
        "processor_type",
        "ProcessorTypeRegistry",
        lambda: __import__(
            "kait_os_main.core.execution.processor_types.registry", fromlist=["ProcessorTypeRegistry"]
        ).ProcessorTypeRegistry.get_instance(),
    )


def _get_viewport_registry():
    return _lazy_get_registry(
        "viewport_slot",
        "ViewportSlotRegistry",
        lambda: __import__(
            "kait_os_main.core.viewport.registry", fromlist=["ViewportSlotRegistry"]
        ).ViewportSlotRegistry.get_instance(),
    )


def _get_node_registry():
    return _lazy_get_registry(
        "node_executor",
        "NodeTypeRegistry",
        lambda: __import__(
            "kait_os_main.core.orchestration.graph.nodes.registry", fromlist=["NodeTypeRegistry"]
        ).NodeTypeRegistry.get_initialized_instance(),
    )


def _get_segment_registry():
    return _lazy_get_registry(
        "segment_registry",
        "SegmentRegistry",
        lambda: __import__(
            "kait_os_main.core.common.segment_registry", fromlist=["segment_registry"]
        ).segment_registry,
    )


def _get_connector_registry():
    return _lazy_get_registry(
        "connector_registry",
        "ConnectorRegistry",
        lambda: __import__("kait_os_main.services.connector_handlers", fromlist=["connector_registry"]).connector_registry,
    )


def _get_connector_handler_registry():
    return _lazy_get_registry(
        "connector_handler_registry",
        "ConnectorHandlerRegistry",
        lambda: __import__(
            "kait_os_main.services.connector_handlers.handler_registry", fromlist=["ConnectorHandlerRegistry"]
        ).ConnectorHandlerRegistry.get_instance(),
    )


def _get_edge_registry():
    return _lazy_get_registry(
        "edge_registry",
        "EdgeRegistry",
        lambda: __import__(
            "kait_os_main.core.orchestration.graph.edges.registry", fromlist=["EdgeRegistry"]
        ).EdgeRegistry.get_instance(),
    )


def _get_session_registry():
    return _lazy_get_registry(
        "session_registry",
        "SessionRegistry",
        lambda: __import__("kait_os_main.core.sessions.registry", fromlist=["SessionRegistry"]).SessionRegistry.get_instance(),
    )


def _get_binder_registry():
    return _lazy_get_registry(
        "binder_registry",
        "BinderRegistry",
        lambda: __import__(
            "kait_os_main.core.execution.processor_types.mixins.binders.registry", fromlist=["BinderRegistry"]
        ).BinderRegistry.get_instance(),
    )


CATEGORY_REGISTRY_GETTERS: dict[str, Callable[[], Any]] = {
    "handlers": _get_handler_registry,
    "directs": _get_direct_registry,
    "providers": _get_llm_provider_registry,
    "embedding": _get_embedding_provider_registry,
    "rag": _get_rag_provider_registry,
    "stt": _get_stt_provider_registry,
    "tts": _get_tts_provider_registry,
    "realtime": _get_realtime_provider_registry,
    "music_generation": _get_music_generation_provider_registry,
    "ocr": _get_ocr_provider_registry,
    "image_editing": _get_image_editing_registry,
    "filters": _get_filter_registry,
    "parsers": _get_input_parser_registry,
    "processors": _get_processor_type_registry,
    "viewports": _get_viewport_registry,
    "storage": _get_storage_provider_registry,
    "nodes": _get_node_registry,
    "edges": _get_edge_registry,
    "sessions": _get_session_registry,
    "binders": _get_binder_registry,
    "segments": _get_segment_registry,
    "connectors": _get_connector_registry,
    "connector_handlers": _get_connector_handler_registry,
}

DIRECT_CATEGORY_REGISTRY_GETTERS: dict[str, Callable[[], Any]] = {
    "direct": _get_direct_registry,
    "llm": _get_llm_provider_registry,
    "embedding": _get_embedding_provider_registry,
    "rag": _get_rag_provider_registry,
    "stt": _get_stt_provider_registry,
    "tts": _get_tts_provider_registry,
    "realtime": _get_realtime_provider_registry,
    "music_generation": _get_music_generation_provider_registry,
    "ocr": _get_ocr_provider_registry,
    "image_editing": _get_image_editing_registry,
}


def get_registry_by_category(category: str):
    """Resolve category to lazy registry getter."""
    getter = CATEGORY_REGISTRY_GETTERS.get(category)
    return getter() if getter else None


def get_direct_registries() -> dict[str, Any]:
    """Return all registries exposed in the directs listing."""
    registries: dict[str, Any] = {}
    for category, getter in DIRECT_CATEGORY_REGISTRY_GETTERS.items():
        registry = getter()
        if registry:
            registries[category] = registry
    return registries


def extract_plugin_info(registry, type_name: str, *, category_override: str | None = None) -> PluginInfo:
    """Extract plugin metadata from registry manifest."""
    manifest = registry.get_manifest(type_name) if registry else None
    if not manifest:
        return PluginInfo(type_name=type_name, is_plugin=False, category=category_override)

    return PluginInfo(
        type_name=type_name,
        display_name=manifest.get("display_name") or manifest.get("label"),
        description=manifest.get("description"),
        version=manifest.get("version"),
        is_plugin=manifest.get("_is_plugin", False),
        source_path=manifest.get("_source_path"),
        category=category_override or manifest.get("category"),
    )


def extract_segment_info(segment_registry, type_name: str) -> PluginInfo:
    """Extract plugin info for segment types."""
    if not segment_registry:
        return PluginInfo(type_name=type_name, is_plugin=False)

    type_def = segment_registry.get_type(type_name)
    if not type_def:
        return PluginInfo(type_name=type_name, is_plugin=False)

    return PluginInfo(
        type_name=type_name,
        display_name=type_def.get("display_name"),
        description=type_def.get("description"),
        version=type_def.get("version"),
        is_plugin=type_def.get("_is_plugin", False),
        source_path=type_def.get("_source_path"),
        category=type_def.get("category"),
    )


def extract_connector_info(connector_registry, connector_id: str) -> PluginInfo:
    """Extract plugin info for connector configs."""
    if not connector_registry:
        return PluginInfo(type_name=connector_id, is_plugin=False)

    config = connector_registry.get_config_safe(connector_id)
    if not config:
        return PluginInfo(type_name=connector_id, is_plugin=False)

    return PluginInfo(
        type_name=connector_id,
        display_name=config.get("display_name"),
        description=config.get("description"),
        version=config.get("version"),
        is_plugin=config.get("_is_plugin", False),
        source_path=config.get("_source_path"),
        category=config.get("category"),
    )


__all__ = [
    "PluginInfo",
    "get_registry_by_category",
    "get_direct_registries",
    "extract_plugin_info",
    "extract_segment_info",
    "extract_connector_info",
    "_get_handler_registry",
    "_get_filter_registry",
    "_get_node_registry",
    "_get_edge_registry",
    "_get_session_registry",
    "_get_binder_registry",
    "_get_segment_registry",
    "_get_connector_registry",
    "_get_connector_handler_registry",
    "CATEGORY_REGISTRY_GETTERS",
    "DIRECT_CATEGORY_REGISTRY_GETTERS",
]
