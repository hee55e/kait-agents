from __future__ import annotations

from typing import Any

from .contracts import WORLD_ROUTES


DEFAULT_BINDING_SET_NAME = "world_default"

DEFAULT_ROUTE_SELECTIONS: dict[str, str] = {
    "QUERY->WEB_RESULTS": "exa.search",
    "URL->DOCUMENT": "tavily.extract",
    "DOCUMENT->MATCH_SPANS": "local.find",
    "DOCUMENT->RELEVANT_PASSAGES": "local.passages",
    "QUERY->IMAGE_RESULTS": "tavily.image_search",
    "TIME_QUERY->TIME_SNAPSHOT": "local.time",
    "EXPRESSION->CALCULATION_RESULT": "local.calculate",
}


def _coerce_engine_id(value: Any) -> tuple[str | None, bool]:
    from .registry import get_world_registry

    if isinstance(value, str):
        engine_id = value.strip()
        return (engine_id or None, False)
    if not isinstance(value, dict):
        return (None, False)
    engine_id = str(value.get("engine_id") or "").strip()
    if engine_id:
        return (engine_id, False)
    target_ref = str(value.get("target_ref") or "").strip()
    if target_ref:
        return (get_world_registry().engine_id_for_target_ref(target_ref), True)
    return (None, False)


def normalize_route_selections_payload(raw_value: Any) -> tuple[dict[str, str], str]:
    if not isinstance(raw_value, dict):
        return {}, "route_engine_ids"
    normalized: dict[str, str] = {}
    used_target_fallback = False
    for route in WORLD_ROUTES:
        engine_id, used_target = _coerce_engine_id(raw_value.get(route))
        if engine_id:
            normalized[route] = engine_id
            used_target_fallback = used_target_fallback or used_target
    if used_target_fallback:
        return normalized, "legacy_route_targets"
    return normalized, "route_engine_ids"


def build_default_binding_set_payload() -> dict[str, Any]:
    return {
        "binding_set_id": "00000000-0000-0000-0000-000000000000",
        "name": DEFAULT_BINDING_SET_NAME,
        "display_name": "Default World",
        "description": None,
        "route_selections": dict(DEFAULT_ROUTE_SELECTIONS),
        "storage_contract": "route_engine_ids",
        "is_default": True,
        "is_active": True,
    }


def binding_set_to_payload(record: Any) -> dict[str, Any]:
    if isinstance(record, dict):
        raw_route_selections = record.get("route_selections") or record.get("bindings")
        route_selections, storage_contract = normalize_route_selections_payload(raw_route_selections)
        return {
            "binding_set_id": str(record.get("binding_set_id") or ""),
            "name": record.get("name"),
            "display_name": record.get("display_name"),
            "description": record.get("description"),
            "route_selections": route_selections,
            "storage_contract": record.get("storage_contract") or storage_contract,
            "is_default": bool(record.get("is_default", False)),
            "is_active": bool(record.get("is_active", True)),
        }
    raw_route_selections = getattr(record, "route_selections", None)
    if raw_route_selections is None:
        raw_route_selections = getattr(record, "bindings", None)
    route_selections, storage_contract = normalize_route_selections_payload(raw_route_selections)
    return {
        "binding_set_id": str(getattr(record, "binding_set_id", "")),
        "name": getattr(record, "name", None),
        "display_name": getattr(record, "display_name", None),
        "description": getattr(record, "description", None),
        "route_selections": route_selections,
        "storage_contract": storage_contract,
        "is_default": bool(getattr(record, "is_default", False)),
        "is_active": bool(getattr(record, "is_active", True)),
    }
