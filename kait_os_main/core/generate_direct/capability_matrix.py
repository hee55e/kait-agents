from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
from kait_os_main.schemas.generate_binding import GENERATE_OUTPUT_SLOTS
from kait_os_main.tools.tool_policy import decide_tool_allowed
from .binding_sets import normalize_engine_options_payload, normalize_slot_selections_payload
from .credential_requirements import resolve_generate_credential_readiness
from .registry import get_generate_registry
from .configuration import resolve_generate_configuration, _selected_route_options_payload

_TRANSFORMS = (
    ("TEXT", "IMAGE", "IMAGE", "image_generation"),
    ("IMAGE", "IMAGE", "IMAGE", "image_generation"),
    ("TEXT", "VIDEO", "VIDEO", "video_generation"),
    ("IMAGE", "VIDEO", "VIDEO", "video_generation"),
    ("VIDEO", "VIDEO", "VIDEO", "video_generation"),
    ("TEXT", "TTS", "TTS", "audio_generation"),
    ("TEXT", "AUDIO", "AUDIO", "audio_generation"),
    ("IMAGE", "AUDIO", "AUDIO", "audio_generation"),
    ("AUDIO", "STT", "STT", "text"),
)


def _normalize_operation(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized or None


def _operation_readiness_payload(
    *,
    registry: Any,
    selected_engine_id: str | None,
    from_modality: str,
    to_modality: str,
    operation: str | None,
    resolved_route: Any,
) -> dict[str, Any] | None:
    if not selected_engine_id:
        return None
    available_operations = sorted(
        set(registry.list_operations_for_engine_transform(selected_engine_id, from_modality, to_modality))
    )
    if not available_operations:
        return None
    requested_operation = _normalize_operation(operation)
    route_metadata = getattr(resolved_route, "metadata", None)
    route_metadata = route_metadata if isinstance(route_metadata, dict) else {}
    resolved_operation = _normalize_operation(route_metadata.get("operation"))
    required = len(available_operations) > 1
    satisfied = resolved_route is not None and (not requested_operation or requested_operation == resolved_operation)
    return {
        "requested_operation": requested_operation,
        "resolved_operation": resolved_operation,
        "available_operations": available_operations,
        "required": required,
        "satisfied": satisfied,
    }


def _to_json_safe(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return dict(value)
    return None


def _to_json_safe_list(values: list[Any] | tuple[Any, ...]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in values or []:
        converted = _to_json_safe(item)
        if converted is not None:
            normalized.append(converted)
    return normalized


def _engine_payload(engine: Any) -> dict[str, Any] | None:
    """Return the compact engine identity payload used in capability rows."""
    payload = _to_json_safe(engine)
    if payload is None:
        return None
    return {
        "engine_id": payload.get("engine_id"),
        "slot": payload.get("slot"),
        "display_name": payload.get("display_name"),
    }


def _route_payload(route: Any) -> dict[str, Any] | None:
    """Return the compact route payload needed for execution follow-up."""
    payload = _to_json_safe(route)
    if payload is None:
        return None
    return {
        "route_id": payload.get("route_id"),
        "engine_id": payload.get("engine_id"),
        "target_ref": payload.get("target_ref"),
        "transform": str(payload.get("transform") or f"{payload.get('from_modality')}->{payload.get('to_modality')}"),
        "output_segment_type": payload.get("output_segment_type"),
        "output_modality": payload.get("output_modality"),
    }


def _route_is_allowed(route: Any, profile: Any) -> tuple[bool, str | None]:
    decision = decide_tool_allowed(
        {
            "name": route.dependency_manual_name or route.target_ref,
            "category": "media",
            "tool_provider": {"provider_type": "http"},
        },
        tool_name=route.dependency_manual_name or route.target_ref,
        profile=profile,
    )
    if not decision.allowed:
        return False, decision.reason
    return True, None


def build_generate_capability_matrix_sync(
    *,
    binding_payload: dict[str, Any] | None = None,
    operation: str | None = None,
    request_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _build_generate_capability_matrix_sync(binding_payload=binding_payload, operation=operation, request_options=request_options)


def _build_generate_capability_matrix_sync(
    *,
    binding_payload: dict[str, Any] | None = None,
    credential_by_route_id: dict[str, dict[str, Any]] | None = None,
    operation: str | None = None,
    request_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    registry = get_generate_registry()
    profile = get_active_capability_profile()
    slot_selections, storage_contract = normalize_slot_selections_payload(binding_payload or {})
    rows: list[dict[str, Any]] = []
    slot_rows: list[dict[str, Any]] = []

    for slot in GENERATE_OUTPUT_SLOTS:
        selected_engine_id = slot_selections.get(slot)
        selected_engine = registry.get_engine(selected_engine_id) if selected_engine_id else None
        slot_rows.append(
            {
                "slot": slot,
                "selected_engine_id": selected_engine_id,
                "selected_engine": _engine_payload(selected_engine),
                "candidate_engines": [_engine_payload(engine) for engine in registry.list_engines(slot) if _engine_payload(engine) is not None],
            }
        )

    for from_modality, to_modality, slot, segment_type in _TRANSFORMS:
        transform = f"{from_modality}->{to_modality}"
        candidate_engines = tuple(registry.list_engines_for_transform(slot, from_modality, to_modality))
        candidate_engine_payloads = [
            payload for payload in (_engine_payload(engine) for engine in candidate_engines) if payload is not None
        ]
        selected_engine_id = slot_selections.get(slot)
        selected_engine = registry.get_engine(selected_engine_id) if selected_engine_id else None
        selected_engine_payload = _engine_payload(selected_engine)
        resolved_route = (
            registry.resolve_engine_route(
                selected_engine_id or "",
                from_modality,
                to_modality,
                operation=operation,
            )
            if selected_engine_id
            else None
        )
        operation_readiness = _operation_readiness_payload(
            registry=registry,
            selected_engine_id=selected_engine_id,
            from_modality=from_modality,
            to_modality=to_modality,
            operation=operation,
            resolved_route=resolved_route,
        )
        resolved_route_payload = _route_payload(resolved_route)
        configuration = resolve_generate_configuration(resolved_route, binding_payload=binding_payload, request_options=request_options) if resolved_route else None
        selected_options = _selected_route_options_payload(resolved_route, configuration)
        option_readiness = configuration.readiness_payload() if configuration else None
        effective_configuration = configuration.public_payload() if configuration else None
        status = "unsupported"
        reason_code = "unsupported_transform"
        reason = "Generate registry has no engine route for this transform"

        if candidate_engines:
            status = "supported_but_unconfigured"
            reason_code = "no_binding"
            reason = f"No {slot} engine selected for this transform"

        credential_readiness = None
        configure_action = None
        if selected_engine_id and selected_engine is None:
            status = "configured_but_blocked"
            reason_code = "provider_dependency_missing"
            reason = f"Selected {slot} engine is not registered: {selected_engine_id}"
        elif (
            selected_engine
            and operation_readiness is not None
            and operation_readiness.get("required")
            and not operation_readiness.get("requested_operation")
        ):
            status = "configured_but_blocked"
            reason_code = "missing_operation"
            operations = ", ".join(str(item) for item in operation_readiness.get("available_operations") or [])
            reason = f"Selected {slot} engine requires options.operation for {transform}. Choose one of: {operations}"
        elif (
            selected_engine
            and operation_readiness is not None
            and operation_readiness.get("requested_operation")
            and not operation_readiness.get("satisfied")
        ):
            status = "configured_but_blocked"
            reason_code = "invalid_operation"
            requested_operation = operation_readiness.get("requested_operation")
            operations = ", ".join(str(item) for item in operation_readiness.get("available_operations") or [])
            reason = f"Unsupported options.operation '{requested_operation}' for {transform}. Choose one of: {operations}"
        elif selected_engine and resolved_route is None and candidate_engines:
            status = "supported_but_unconfigured"
            reason_code = "selected_engine_unsupported_transform"
            reason = f"Selected {slot} engine does not support {transform}"
        elif resolved_route is not None:
            allowed, policy_reason = _route_is_allowed(resolved_route, profile)
            if allowed:
                credential_readiness = (credential_by_route_id or {}).get(resolved_route.route_id)
                missing_options = (
                    option_readiness.get("missing_options")
                    if isinstance(option_readiness, dict)
                    else []
                ) or []
                if configuration and configuration.errors:
                    status = "configured_but_blocked"
                    reason_code = "invalid_configuration"
                    reason = "; ".join(item["field"] + ": " + item["message"] for item in configuration.errors)
                elif missing_options:
                    status = "configured_but_blocked"
                    reason_code = "required_option_missing"
                    reason = "Missing required Generate engine option(s): " + ", ".join(str(item) for item in missing_options)
                    configure_action = {
                        "type": "open_generate_engine_options",
                        "connector_id": "native-generate",
                        "slot": slot,
                        "engine_id": selected_engine_id,
                        "transform": transform,
                        "option_name": str(missing_options[0]),
                        "catalog_action": "list_engine_options",
                    }
                    operation_scope = option_readiness.get("operation") if isinstance(option_readiness, dict) else None
                    if operation_scope:
                        configure_action["operation"] = operation_scope
                elif credential_readiness is None or credential_readiness.get("satisfied"):
                    status = "available"
                    reason_code = None
                    reason = None
                else:
                    status = "configured_but_blocked"
                    reason_code = credential_readiness.get("status") or "required_env_missing"
                    missing = credential_readiness.get("missing_env_keys") or []
                    reason = (
                        "Provider OAuth profile requires attention: " + str(reason_code)
                        if str(reason_code).startswith("oauth_")
                        else "Generate connector requires attention: " + str(reason_code)
                        if str(reason_code).startswith("connector_")
                        else "Missing Generate credential env key(s): " + ", ".join(str(item) for item in missing)
                    )
                    configure_action = {
                        "type": "open_generate_engine_credentials",
                        "connector_id": "native-generate",
                        "slot": slot,
                        "engine_id": selected_engine_id,
                        "transform": transform,
                        "missing_env_keys": missing,
                    }
                    if str(reason_code).startswith("oauth_"):
                        configure_action.update({
                            "provider": credential_readiness.get("provider") or "openai",
                            "auth_mode": credential_readiness.get("auth_mode"),
                            "oauth_profile_id": credential_readiness.get("oauth_profile_id"),
                        })
            else:
                status = "configured_but_blocked"
                reason_code = "hidden_by_runtime_profile"
                reason = policy_reason

        rows.append(
            {
                "transform": transform,
                "from": from_modality,
                "to": to_modality,
                "slot": slot,
                "status": status,
                "reason_code": reason_code,
                "reason": reason,
                "requires_approval": False,
                "prompt_supported": True,
                "prompt_required": bool(resolved_route.prompt_required if resolved_route is not None else (to_modality in {"IMAGE", "VIDEO", "AUDIO", "TTS"} and from_modality == "TEXT")),
                "selected_engine": selected_engine_payload,
                "resolved_route": resolved_route_payload,
                "credential_readiness": credential_readiness,

                "option_readiness": option_readiness,
                "operation_readiness": operation_readiness,
                "configure_action": configure_action,
                "selected_options": selected_options,
                "effective_configuration": effective_configuration,
                "candidate_engines": candidate_engine_payloads,
                "output_segment_type": str(resolved_route.output_segment_type if resolved_route is not None else segment_type),
                "output_modality": str(resolved_route.output_modality if resolved_route is not None else ("TEXT" if to_modality == "STT" else to_modality)),
            }
        )
    return {
        "transforms": rows,
        "slots": slot_rows,
        "binding_set": {
            **dict(binding_payload or {}),
            "slot_selections": slot_selections,
            "storage_contract": storage_contract,
            "engine_env_key_refs": dict((binding_payload or {}).get("engine_env_key_refs") or {}),
            "engine_options": normalize_engine_options_payload(binding_payload or {}),
        },
    }


async def build_generate_capability_matrix(
    *,
    binding_payload: dict[str, Any] | None = None,
    db: Any = None,
    user_id: Any = None,
    env_values: dict[str, Any] | None = None,
    operation: str | None = None,
    request_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    registry = get_generate_registry()
    slot_selections, _ = normalize_slot_selections_payload(binding_payload or {})
    credential_by_route_id: dict[str, dict[str, Any]] = {}
    for from_modality, to_modality, slot, _segment_type in _TRANSFORMS:
        selected_engine_id = slot_selections.get(slot)
        if not selected_engine_id:
            continue
        route = registry.resolve_engine_route(
            selected_engine_id,
            from_modality,
            to_modality,
            operation=operation,
        )
        if route is None or route.route_id in credential_by_route_id:
            continue
        credential_by_route_id[route.route_id] = await resolve_generate_credential_readiness(
            route=route,
            binding_payload=binding_payload or {},
            env_values=env_values,
            db=db,
            user_id=user_id,
            resolved_options=resolve_generate_configuration(route, binding_payload=binding_payload, request_options=request_options).options,
        )
    return _build_generate_capability_matrix_sync(
        binding_payload=binding_payload,
        credential_by_route_id=credential_by_route_id,
        operation=operation,
        request_options=request_options,
    )
