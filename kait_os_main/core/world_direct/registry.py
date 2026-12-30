from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Iterable

from kait_os_main.core.common.registry_base import RegistryBase

from .contracts import WORLD_ROUTES, WorldEngineDescriptor, WorldRouteDescriptor


_BUILTIN_ENGINES: tuple[WorldEngineDescriptor, ...] = (
    WorldEngineDescriptor(
        engine_id="exa.search",
        display_name="Exa Search",
        provider="exa",
        slot="SEARCH",
        supported_routes=("QUERY->WEB_RESULTS",),
        target_type="utcp_tool",
        target_ref="exa_search",
        env_keys=("EXA_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="tavily.search",
        display_name="Tavily Search",
        provider="tavily",
        slot="SEARCH",
        supported_routes=("QUERY->WEB_RESULTS",),
        target_type="utcp_tool",
        target_ref="tavily_search",
        env_keys=("TAVILY_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="serper.search",
        display_name="Serper Search",
        provider="serper",
        slot="SEARCH",
        supported_routes=("QUERY->WEB_RESULTS",),
        target_type="utcp_tool",
        target_ref="serper_search",
        env_keys=("SERPER_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="brave.web",
        display_name="Brave Web Search",
        provider="brave",
        slot="SEARCH",
        supported_routes=("QUERY->WEB_RESULTS",),
        target_type="utcp_tool",
        target_ref="brave_web_search",
        env_keys=("BRAVE_SEARCH_STORAGE_API_KEY",),
        metadata={"explicit_selection_only": True},
    ),
    WorldEngineDescriptor(
        engine_id="tavily.extract",
        display_name="Tavily Extract",
        provider="tavily",
        slot="DOCUMENT",
        supported_routes=("URL->DOCUMENT",),
        target_type="utcp_tool",
        target_ref="tavily_extract",
        env_keys=("TAVILY_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="firecrawl.scrape",
        display_name="Firecrawl Scrape",
        provider="firecrawl",
        slot="DOCUMENT",
        supported_routes=("URL->DOCUMENT",),
        target_type="utcp_tool",
        target_ref="firecrawl_scrape",
        env_keys=("FIRECRAWL_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="context.dev",
        display_name="Context.dev Scrape",
        provider="contextdev",
        slot="DOCUMENT",
        supported_routes=("URL->DOCUMENT",),
        target_type="adapter",
        target_ref="contextdev_scrape",
        # Deliberately no env_keys: web scrape works without a key (rate limited,
        # never billed), so requiring CONTEXT_DEV_API_KEY here would report the
        # engine as unconfigured and drop it from fallback candidates.
        metadata={"optional_env_key": "CONTEXT_DEV_API_KEY", "keyless_supported": True},
    ),
    WorldEngineDescriptor(
        engine_id="jina.reader",
        display_name="Jina Reader",
        provider="jina",
        slot="DOCUMENT",
        supported_routes=("URL->DOCUMENT",),
        target_type="adapter",
        target_ref="jina_reader",
    ),
    WorldEngineDescriptor(
        engine_id="local.find",
        display_name="Local Find",
        provider="local",
        slot="LOCAL",
        supported_routes=("DOCUMENT->MATCH_SPANS",),
        target_type="local",
        target_ref="find",
    ),
    WorldEngineDescriptor(
        engine_id="local.passages",
        display_name="Local Passages",
        provider="local",
        slot="LOCAL",
        supported_routes=("DOCUMENT->RELEVANT_PASSAGES",),
        target_type="local",
        target_ref="passages",
    ),
    WorldEngineDescriptor(
        engine_id="tavily.image_search",
        display_name="Tavily Image Search",
        provider="tavily",
        slot="IMAGE",
        supported_routes=("QUERY->IMAGE_RESULTS",),
        target_type="utcp_tool",
        target_ref="tavily_image_search",
        env_keys=("TAVILY_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="serpapi.image_search",
        display_name="SerpAPI Image Search",
        provider="serpapi",
        slot="IMAGE",
        supported_routes=("QUERY->IMAGE_RESULTS",),
        target_type="utcp_tool",
        target_ref="serpapi_image_search",
        env_keys=("SERPAPI_API_KEY",),
    ),
    WorldEngineDescriptor(
        engine_id="brave.image",
        display_name="Brave Image Search",
        provider="brave",
        slot="IMAGE",
        supported_routes=("QUERY->IMAGE_RESULTS",),
        target_type="utcp_tool",
        target_ref="brave_image_search",
        env_keys=("BRAVE_SEARCH_STORAGE_API_KEY",),
        metadata={"explicit_selection_only": True},
    ),
    WorldEngineDescriptor(
        engine_id="local.time",
        display_name="Local Time",
        provider="local",
        slot="LOCAL",
        supported_routes=("TIME_QUERY->TIME_SNAPSHOT",),
        target_type="local",
        target_ref="time",
    ),
    WorldEngineDescriptor(
        engine_id="local.calculate",
        display_name="Local Calculate",
        provider="local",
        slot="LOCAL",
        supported_routes=("EXPRESSION->CALCULATION_RESULT",),
        target_type="local",
        target_ref="calculate",
    ),
)


def _route(
    route_id: str,
    route: str,
    operation: str,
    source_type: str,
    target_result_type: str,
    engine_id: str,
    target_ref: str,
    *,
    dependency_kind: str = "utcp_tool",
    output_normalizer: str,
    risk: str = "medium",
    argument_map: dict[str, object] | None = None,
) -> WorldRouteDescriptor:
    return WorldRouteDescriptor(
        route_id=route_id,
        route=route,
        operation=operation,
        source_type=source_type,
        target_result_type=target_result_type,
        engine_id=engine_id,
        dependency_kind=dependency_kind,  # type: ignore[arg-type]
        target_ref=target_ref,
        argument_map=argument_map or {},
        output_normalizer=output_normalizer,
        risk=risk,  # type: ignore[arg-type]
    )


_BUILTIN_ROUTES: tuple[WorldRouteDescriptor, ...] = (
    _route("route:exa_search_web", "QUERY->WEB_RESULTS", "search", "QUERY", "WEB_RESULTS", "exa.search", "exa_search", output_normalizer="search_results"),
    _route("route:tavily_search_web", "QUERY->WEB_RESULTS", "search", "QUERY", "WEB_RESULTS", "tavily.search", "tavily_search", output_normalizer="search_results"),
    _route("route:serper_search_web", "QUERY->WEB_RESULTS", "search", "QUERY", "WEB_RESULTS", "serper.search", "serper_search", output_normalizer="search_results"),
    _route("route:brave_web_search", "QUERY->WEB_RESULTS", "search", "QUERY", "WEB_RESULTS", "brave.web", "brave_web_search", output_normalizer="search_results"),
    _route("route:tavily_extract_document", "URL->DOCUMENT", "open", "URL", "DOCUMENT", "tavily.extract", "tavily_extract", output_normalizer="document"),
    _route("route:firecrawl_scrape_document", "URL->DOCUMENT", "open", "URL", "DOCUMENT", "firecrawl.scrape", "firecrawl_scrape", output_normalizer="document"),
    _route("route:jina_reader_document", "URL->DOCUMENT", "open", "URL", "DOCUMENT", "jina.reader", "jina_reader", dependency_kind="adapter", output_normalizer="document"),
    _route("route:contextdev_scrape_document", "URL->DOCUMENT", "open", "URL", "DOCUMENT", "context.dev", "contextdev_scrape", dependency_kind="adapter", output_normalizer="document"),
    _route("route:local_find", "DOCUMENT->MATCH_SPANS", "find", "DOCUMENT", "MATCH_SPANS", "local.find", "find", dependency_kind="local", output_normalizer="match_spans", risk="low"),
    _route("route:local_passages", "DOCUMENT->RELEVANT_PASSAGES", "passages", "DOCUMENT", "RELEVANT_PASSAGES", "local.passages", "passages", dependency_kind="local", output_normalizer="relevant_passages", risk="low"),
    _route("route:tavily_image_search", "QUERY->IMAGE_RESULTS", "image_search", "QUERY", "IMAGE_RESULTS", "tavily.image_search", "tavily_image_search", output_normalizer="image_results"),
    _route("route:serpapi_image_search", "QUERY->IMAGE_RESULTS", "image_search", "QUERY", "IMAGE_RESULTS", "serpapi.image_search", "serpapi_image_search", output_normalizer="image_results"),
    _route("route:brave_image_search", "QUERY->IMAGE_RESULTS", "image_search", "QUERY", "IMAGE_RESULTS", "brave.image", "brave_image_search", output_normalizer="image_results"),
    _route("route:local_time", "TIME_QUERY->TIME_SNAPSHOT", "time", "TIME_QUERY", "TIME_SNAPSHOT", "local.time", "time", dependency_kind="local", output_normalizer="time_snapshot", risk="low"),
    _route("route:local_calculate", "EXPRESSION->CALCULATION_RESULT", "calculate", "EXPRESSION", "CALCULATION_RESULT", "local.calculate", "calculate", dependency_kind="local", output_normalizer="calculation_result", risk="low"),
)


class WorldRegistry(RegistryBase[WorldEngineDescriptor]):
    _base_class: ClassVar[type[WorldEngineDescriptor]] = WorldEngineDescriptor

    def _get_discovery_paths(self) -> list[Path]:
        return []

    def list_engines(self, slot: str | None = None) -> tuple[WorldEngineDescriptor, ...]:
        if slot is None:
            return _BUILTIN_ENGINES
        normalized_slot = str(slot or "").strip().upper()
        return tuple(engine for engine in _BUILTIN_ENGINES if engine.slot == normalized_slot)

    def list_routes(self) -> tuple[WorldRouteDescriptor, ...]:
        return _BUILTIN_ROUTES

    def get_engine(self, engine_id: str) -> WorldEngineDescriptor | None:
        requested = str(engine_id or "").strip()
        for engine in _BUILTIN_ENGINES:
            if engine.engine_id == requested:
                return engine
        return None

    def get_route(self, route_id: str) -> WorldRouteDescriptor | None:
        requested = str(route_id or "").strip()
        for route in _BUILTIN_ROUTES:
            if route.route_id == requested:
                return route
        return None

    def resolve_engine_route(self, engine_id: str, route: str) -> WorldRouteDescriptor | None:
        requested_route = str(route or "").strip().upper()
        if requested_route not in WORLD_ROUTES:
            return None
        engine = self.get_engine(engine_id)
        if engine is None or not engine.supports_route(requested_route):
            return None
        for descriptor in _BUILTIN_ROUTES:
            if descriptor.engine_id == engine.engine_id and descriptor.route == requested_route:
                return descriptor
        return None

    def resolve_default_route(self, route: str, binding_payload: dict[str, object] | None = None) -> WorldRouteDescriptor | None:
        from .binding_sets import build_default_binding_set_payload, normalize_route_selections_payload

        payload = dict(binding_payload or build_default_binding_set_payload())
        route_selections, _storage_contract = normalize_route_selections_payload(payload.get("route_selections"))
        engine_id = route_selections.get(str(route or "").strip().upper())
        if engine_id:
            return self.resolve_engine_route(engine_id, route)
        candidates = tuple(
            engine for engine in self.list_candidate_engines(route)
            if not engine.metadata.get("explicit_selection_only")
        )
        if not candidates:
            return None
        return self.resolve_engine_route(candidates[0].engine_id, route)

    def list_candidate_engines(self, route: str) -> tuple[WorldEngineDescriptor, ...]:
        requested_route = str(route or "").strip().upper()
        if requested_route not in WORLD_ROUTES:
            return ()
        return tuple(engine for engine in _BUILTIN_ENGINES if engine.supports_route(requested_route))

    def engine_id_for_target_ref(self, target_ref: str) -> str | None:
        requested = str(target_ref or "").strip()
        for route in _BUILTIN_ROUTES:
            if route.target_ref == requested or route.route_id == requested:
                return route.engine_id
        return None

    def iter_routes_for_operation(self, operation: str) -> Iterable[WorldRouteDescriptor]:
        requested = str(operation or "").strip().lower()
        for route in _BUILTIN_ROUTES:
            if route.operation == requested:
                yield route


_REGISTRY = WorldRegistry()


def get_world_registry() -> WorldRegistry:
    return _REGISTRY
