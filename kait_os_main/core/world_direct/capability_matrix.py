from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any, Iterable

from .binding_sets import normalize_route_selections_payload
from .contracts import WORLD_ROUTES, WORLD_ROUTE_OPERATIONS
from .registry import get_world_registry


def _to_json_safe(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return dict(value)
    return None


def _engine_payload(engine: Any) -> dict[str, Any] | None:
    payload = _to_json_safe(engine)
    if payload is None:
        return None
    return {
        "engine_id": payload.get("engine_id"),
        "slot": payload.get("slot"),
        "display_name": payload.get("display_name"),
    }


def _candidate_payload(engine: Any) -> dict[str, Any] | None:
    payload = _engine_payload(engine)
    if payload is None:
        return None
    payload["supported_paths"] = list(getattr(engine, "supported_routes", ()) or ())
    return payload


def _route_payload(route: Any) -> dict[str, Any] | None:
    payload = _to_json_safe(route)
    if payload is None:
        return None
    return {
        "route_id": payload.get("route_id"),
        "route": payload.get("route"),
        "operation": payload.get("operation"),
        "target_type": payload.get("dependency_kind"),
        "target_ref": payload.get("target_ref"),
        "output_normalizer": payload.get("output_normalizer"),
    }


def build_world_capability_matrix(
    *,
    binding_payload: dict[str, Any] | None = None,
    available_env_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    registry = get_world_registry()
    available_env_key_set = {str(key) for key in (available_env_keys or ()) if str(key or "").strip()}
    raw_route_selections = dict((binding_payload or {}).get("route_selections") or {})
    route_selections, storage_contract = normalize_route_selections_payload(raw_route_selections)
    rows: list[dict[str, Any]] = []
    slot_groups: dict[str, dict[str, Any]] = {}

    for route in WORLD_ROUTES:
        operation = WORLD_ROUTE_OPERATIONS[route]
        candidate_engines = registry.list_candidate_engines(route)
        candidate_engine_payloads = [
            payload for payload in (_candidate_payload(engine) for engine in candidate_engines) if payload is not None
        ]
        selected_engine_id = route_selections.get(route)
        selected_engine = registry.get_engine(selected_engine_id) if selected_engine_id else None
        selected_engine_payload = _engine_payload(selected_engine)
        resolved_route = registry.resolve_engine_route(selected_engine_id or "", route) if selected_engine_id else None
        resolved_route_payload = _route_payload(resolved_route)
        missing_env_keys: list[str] = []
        status = "unsupported"
        reason_code = "unsupported_route"
        reason = "World registry has no engine route for this path"

        if candidate_engines:
            status = "supported_but_unconfigured"
            reason_code = "no_binding"
            reason = f"No engine selected for {route}"

        if selected_engine_id and selected_engine is None:
            status = "configured_but_blocked"
            reason_code = "provider_dependency_missing"
            reason = f"Selected World engine is not registered: {selected_engine_id}"
        elif selected_engine and resolved_route is None and candidate_engines:
            status = "supported_but_unconfigured"
            reason_code = "selected_engine_unsupported_route"
            reason = f"Selected World engine does not support {route}"
        elif selected_engine and resolved_route is not None:
            missing_env_keys = [key for key in selected_engine.env_keys if key not in available_env_key_set]
            if missing_env_keys:
                status = "supported_but_unconfigured"
                reason_code = "missing_required_env"
                reason = f"Missing required env key(s): {', '.join(missing_env_keys)}"
            else:
                status = "available"
                reason_code = None
                reason = None

        rows.append(
            {
                "path": route,
                "route": route,
                "operation": operation,
                "status": status,
                "reason_code": reason_code,
                "reason": reason,
                "missing_env_keys": missing_env_keys,
                "requires_approval": False,
                "selected_engine": selected_engine_payload,
                "resolved_route": resolved_route_payload,
                "candidate_engines": candidate_engine_payloads,
            }
        )

        for engine in candidate_engines:
            group = slot_groups.setdefault(
                engine.slot,
                {
                    "slot": engine.slot,
                    "selected_engine": None,
                    "candidate_engines": [],
                },
            )
            candidate = _candidate_payload(engine)
            if candidate is not None:
                group["candidate_engines"].append(candidate)
            if selected_engine is not None and selected_engine.slot == engine.slot:
                group["selected_engine"] = _engine_payload(selected_engine)

    return {
        "paths": rows,
        "slots": list(slot_groups.values()),
        "binding_set": {
            **dict(binding_payload or {}),
            "route_selections": route_selections,
            "storage_contract": storage_contract,
        },
    }
