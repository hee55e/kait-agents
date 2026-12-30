from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping


WORLD_ACTIONS: tuple[str, ...] = (
    "capabilities",
    "resolve",
    "run",
    "search",
    "open",
    "find",
    "passages",
    "image_search",
    "time",
    "calculate",
    "list_binding_sets",
    "get_binding_set",
    "upsert_binding_set",
    "delete_binding_set",
    "activate_binding_set",
)

WORLD_ROUTES: tuple[str, ...] = (
    "QUERY->WEB_RESULTS",
    "URL->DOCUMENT",
    "DOCUMENT->MATCH_SPANS",
    "DOCUMENT->RELEVANT_PASSAGES",
    "QUERY->IMAGE_RESULTS",
    "TIME_QUERY->TIME_SNAPSHOT",
    "EXPRESSION->CALCULATION_RESULT",
)

WORLD_ROUTE_OPERATIONS: dict[str, str] = {
    "QUERY->WEB_RESULTS": "search",
    "URL->DOCUMENT": "open",
    "DOCUMENT->MATCH_SPANS": "find",
    "DOCUMENT->RELEVANT_PASSAGES": "passages",
    "QUERY->IMAGE_RESULTS": "image_search",
    "TIME_QUERY->TIME_SNAPSHOT": "time",
    "EXPRESSION->CALCULATION_RESULT": "calculate",
}

WORLD_OPERATION_ROUTES: dict[str, str] = {operation: route for route, operation in WORLD_ROUTE_OPERATIONS.items()}

WorldTargetType = Literal["utcp_tool", "local", "browser", "adapter"]
WorldCapabilityStatus = Literal["available", "configured_but_blocked", "supported_but_unconfigured", "unsupported"]
WorldRisk = Literal["low", "medium", "high"]


@dataclass(frozen=True, slots=True)
class WorldEngineDescriptor:
    engine_id: str
    display_name: str
    provider: str
    slot: str
    supported_routes: tuple[str, ...]
    target_type: WorldTargetType
    target_ref: str
    env_keys: tuple[str, ...] = ()
    default_options: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def supports_route(self, route: str) -> bool:
        return str(route or "").strip().upper() in self.supported_routes


@dataclass(frozen=True, slots=True)
class WorldRouteDescriptor:
    route_id: str
    route: str
    operation: str
    source_type: str
    target_result_type: str
    engine_id: str
    dependency_kind: WorldTargetType
    target_ref: str
    argument_map: Mapping[str, Any] = field(default_factory=dict)
    output_normalizer: str = "identity"
    risk: WorldRisk = "low"
    requires_confirmation: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def dependency_manual_name(self) -> str | None:
        if self.dependency_kind == "utcp_tool":
            return self.target_ref
        return None

    def supports(self, route: str) -> bool:
        return self.route == str(route or "").strip().upper()
