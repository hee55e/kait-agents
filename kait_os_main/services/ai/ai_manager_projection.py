"""Safe read projections for the canonical native AI Manager.

This module deliberately returns allowlisted metadata only. Provider secrets,
raw processor config, Skill bodies, and unrestricted ORM serialization are not
part of the public manager catalog/inspect contract.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.llm_direct.providers.manifest_resolution import (
    resolve_provider_manifest_for_auth_mode,
)
from kait_os_main.crud.ai import crud_cognitive_architecture, crud_context_filter
from kait_os_main.schemas.profile_image import sanitize_profile_image_url_output
from kait_os_main.services.ai.ai_manager_defaults import default_ai_manager_template
from kait_os_main.services.ai.ai_manager_skill_catalog import resolved_ai_manager_skill_catalog
from kait_os_main.services.ai.ai_manager_tokens import token_settings_projection
from kait_os_main.services.oauth.runtime.preview import preview_oauth_account_binding
from kait_os_main.services.system.provider_credentials_projection import (
    build_provider_availability_index,
)
from kait_os_main.services.system.provider_manifest_catalog import (
    list_providers_by_type,
    load_provider_manifest,
)
from kait_os_main.services.tools.allowed_tools_reconciler import (
    get_all_available_tool_names,
)
from kait_os_main.utils.text_coercion import coerce_optional_text

_NOT_FOUND_OR_NOT_AUTHORIZED = "AI instance was not found or is not authorized."


def _uuid_text(value: Any) -> str | None:
    parsed = coerce_uuid(value)
    return str(parsed) if parsed is not None else None


def _safe_profile(ai_instance: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ai_instance_id": str(ai_instance.ai_instance_id),
        "name": str(ai_instance.name),
        "category": str(ai_instance.category),
    }
    for field in ("description", "purpose"):
        value = coerce_optional_text(getattr(ai_instance, field, None))
        if value is not None:
            payload[field] = value
    tags = [str(item).strip() for item in (getattr(ai_instance, "tags", None) or []) if str(item).strip()]
    if tags:
        payload["tags"] = tags
    image = sanitize_profile_image_url_output(getattr(ai_instance, "profile_image_url", None))
    if image and not image.startswith("data:"):
        payload["profile_image_url"] = image
    elif image:
        payload["profile_image_embedded"] = True
    return payload


def graph_processor_ids(ai_instance: Any) -> list[UUID]:
    pipeline = getattr(ai_instance, "cognitive_pipeline", None)
    if not isinstance(pipeline, dict):
        return []
    nodes = pipeline.get("nodes")
    if not isinstance(nodes, dict):
        return []
    processor_ids: list[UUID] = []
    for node in nodes.values():
        if not isinstance(node, dict):
            continue
        candidates = (
            node.get("processor_id"),
            node.get("processor_unit_id"),
            (node.get("config") or {}).get("processor_id") if isinstance(node.get("config"), dict) else None,
        )
        for candidate in candidates:
            parsed = coerce_uuid(candidate)
            if parsed is not None and parsed not in processor_ids:
                processor_ids.append(parsed)
                break
    return processor_ids


def _safe_processor(processor: Any) -> dict[str, Any]:
    config = getattr(processor, "config", None)
    config = config if isinstance(config, dict) else {}
    provider = coerce_optional_text(config.get("provider"))
    model = coerce_optional_text(config.get("model"))
    reasoning = config.get("reasoning")
    skills = config.get("skills")
    manifest = load_provider_manifest(provider, "llm") if provider else None
    native_tool_names = [
        name
        for item in ((manifest or {}).get("native_tools") or [])
        if isinstance(item, dict)
        and (name := str(item.get("type") or item.get("name") or "").strip())
        and (activation_key := str(item.get("activation_config_key") or "").strip())
        and bool(config.get(activation_key))
    ]
    payload: dict[str, Any] = {
        "processor_id": str(processor.processor_id),
        "name": str(processor.name),
        "processor_type": str(processor.processor_type),
        "category": str(processor.category),
        "allowed_tools": list(getattr(processor, "allowed_tools", None) or []),
        "perception_filter_ids": [str(value) for value in (getattr(processor, "perception_pipeline", None) or [])],
        "exclude_from_final_context": bool(getattr(processor, "exclude_from_final_context", False)),
    }
    if str(processor.processor_type).lower() == "llm":
        payload["token_settings"] = token_settings_projection(config)
    if provider:
        payload["provider"] = provider
    if model:
        payload["model"] = model
    auth_mode = coerce_optional_text(config.get("auth_mode") or config.get("auth_method"))
    if auth_mode:
        payload["auth_mode"] = auth_mode
    if native_tool_names:
        payload["native_tool_names"] = native_tool_names
    if isinstance(reasoning, dict) and reasoning:
        payload["reasoning"] = {
            key: value
            for key, value in reasoning.items()
            if key in {"effort", "summary", "mode", "context"}
        }
    if isinstance(skills, dict):
        payload["skills"] = {
            "enabled": bool(skills.get("enabled", True)),
            "allowed_skills": [
                str(item) for item in (skills.get("allowed_skills") or []) if str(item).strip()
            ],
        }
    return payload


def _safe_provider_catalog_item(summary: dict[str, Any], readiness: dict[str, Any]) -> dict[str, Any]:
    provider = str(summary.get("provider") or summary.get("name") or "").strip()
    manifest = load_provider_manifest(provider, "llm") or {}
    auth_default = coerce_optional_text(manifest.get("auth_default"))
    resolved = resolve_provider_manifest_for_auth_mode(
        manifest,
        auth_mode=auth_default,
        load_manifest=lambda provider_name: load_provider_manifest(provider_name, "llm"),
    )
    methods = [item for item in (manifest.get("auth_methods") or []) if isinstance(item, dict)]
    ready_auth = {str(item) for item in (readiness.get("auth") or [])}
    if methods:
        auth_ready = bool(auth_default and auth_default in ready_auth)
        auth_readiness: dict[str, Any] = {
            "status": "available" if auth_ready else "setup_required",
            "auth_mode": auth_default,
        }
        if not auth_ready and readiness.get("setup"):
            auth_readiness["setup"] = list(readiness.get("setup") or [])
    else:
        auth_readiness = dict(readiness or {"status": "unknown"})

    models: list[dict[str, Any]] = []
    for raw_model in resolved.manifest.get("supported_models") or []:
        if not isinstance(raw_model, dict):
            continue
        model_id = coerce_optional_text(raw_model.get("id"))
        if not model_id:
            continue
        models.append(
            {
                "id": model_id,
                "display_name": coerce_optional_text(raw_model.get("display_name")) or model_id,
                "supports": [str(item) for item in (raw_model.get("supports") or []) if str(item).strip()],
                "context_window": raw_model.get("context_window"),
                "max_output_tokens": raw_model.get("max_output_tokens"),
                "readiness": dict(auth_readiness),
            }
        )
    return {
        "provider": provider,
        "display_name": coerce_optional_text(manifest.get("display_name")) or coerce_optional_text(summary.get("display_name")) or provider,
        "description": coerce_optional_text(manifest.get("description")) or coerce_optional_text(summary.get("description")) or "",
        "auth_default": auth_default,
        "readiness": dict(readiness or {"status": "unknown"}),
        "auth_readiness": auth_readiness,
        "models": models,
    }


async def resolve_owned_ai(
    *,
    db: Any,
    user_id: UUID,
    current_ai_id: UUID | str | None,
    target_ai_id: UUID | str | None,
    target_scope: str,
) -> tuple[Any | None, dict[str, Any] | None]:
    """Resolve self or same-user target without disclosing foreign existence."""

    current_id = coerce_uuid(current_ai_id)
    normalized_scope = str(target_scope or "self").strip().lower()
    if normalized_scope == "self":
        if target_ai_id is not None:
            return None, {"code": "ai_manager_target_unavailable", "message": _NOT_FOUND_OR_NOT_AUTHORIZED}
        target_id = current_id
    else:
        target_id = coerce_uuid(target_ai_id)
    if target_id is None:
        return None, {"code": "ai_manager_target_unavailable", "message": _NOT_FOUND_OR_NOT_AUTHORIZED}
    ai_instance = await crud_cognitive_architecture.get_ai_instance(
        db=db,
        ai_instance_id=target_id,
        user_id=user_id,
    )
    if ai_instance is None:
        return None, {"code": "ai_manager_target_unavailable", "message": _NOT_FOUND_OR_NOT_AUTHORIZED}
    return ai_instance, None


async def inspect_owned_ai(
    *,
    db: Any,
    user_id: UUID,
    current_ai_id: UUID | str | None,
    target_ai_id: UUID | str | None,
    target_scope: str,
    include_processors: bool = True,
) -> dict[str, Any]:
    ai_instance, error = await resolve_owned_ai(
        db=db,
        user_id=user_id,
        current_ai_id=current_ai_id,
        target_ai_id=target_ai_id,
        target_scope=target_scope,
    )
    if error is not None:
        return {"success": False, "error": error}

    result: dict[str, Any] = {
        "success": True,
        "target_scope": "self" if coerce_uuid(ai_instance.ai_instance_id) == coerce_uuid(current_ai_id) else "user_owned",
        "ai": _safe_profile(ai_instance),
    }
    if include_processors:
        processor_ids = graph_processor_ids(ai_instance)
        processors = await crud_cognitive_architecture.get_processor_units_batch(
            db=db,
            processor_ids=processor_ids,
            user_id=user_id,
        )
        by_id = {coerce_uuid(item.processor_id): item for item in processors}
        safe_processors = [
            _safe_processor(by_id[processor_id])
            for processor_id in processor_ids
            if processor_id in by_id
        ]
        provider_names = [
            str(item.get("provider") or "").strip()
            for item in safe_processors
            if str(item.get("provider") or "").strip()
        ]
        readiness = await build_provider_availability_index(
            db=db,
            user_id=user_id,
            providers=provider_names,
        )
        for safe_processor in safe_processors:
            provider_name = str(safe_processor.get("provider") or "").strip()
            if not provider_name:
                continue
            processor = by_id.get(coerce_uuid(safe_processor.get("processor_id")))
            config = getattr(processor, "config", None)
            config = config if isinstance(config, dict) else {}
            manifest = load_provider_manifest(provider_name, "llm") or {}
            methods = [item for item in (manifest.get("auth_methods") or []) if isinstance(item, dict)]
            auth_mode = coerce_optional_text(config.get("auth_mode") or config.get("auth_method") or manifest.get("auth_default"))
            provider_readiness = readiness.get(provider_name.lower(), {})
            ready_auth = {str(item) for item in (provider_readiness.get("auth") or [])}
            oauth_method = next(
                (
                    item
                    for item in methods
                    if str(item.get("id") or item.get("kind") or "").strip() == str(auth_mode or "")
                ),
                None,
            )
            oauth_kind = str((oauth_method or {}).get("kind") or auth_mode or "").strip().lower()
            if oauth_kind in {"oauth", "device_code"}:
                binding = await preview_oauth_account_binding(
                    db=db,
                    user_id=user_id,
                    provider=provider_name,
                    auth_mode=str(auth_mode or ""),
                    model=coerce_optional_text(config.get("model")),
                    processor_config=config,
                    auto_materialize=False,
                )
                safe_processor["auth_ready"] = bool(binding.get("ready"))
                if binding.get("selection") is not None:
                    safe_processor["oauth_account_selection"] = binding.get("selection")
                if not safe_processor["auth_ready"] and binding.get("issue"):
                    safe_processor["auth_issue"] = str(binding.get("issue"))
            else:
                safe_processor["auth_ready"] = (
                    auth_mode in ready_auth
                    if methods
                    else provider_readiness.get("status") == "available"
                )
        result["processors"] = safe_processors
    return result


async def build_ai_manager_catalog(
    *,
    db: Any,
    user_id: UUID,
    current_ai_id: UUID | str | None,
    kinds: list[str] | tuple[str, ...] | set[str] | None = None,
    include_models: bool = True,
    max_items: int = 200,
    request_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    max_items = max(1, min(int(max_items or 200), 500))
    requested = {
        str(item).strip().lower()
        for item in (kinds or {"ai", "provider", "model", "auth_readiness", "context_filter", "tool", "skill"})
        if str(item).strip()
    }
    needs_provider = bool(requested.intersection({"provider", "model", "auth_readiness"}))
    ai_instances = (
        await crud_cognitive_architecture.list_ai_instances(db=db, user_id=user_id)
        if "ai" in requested
        else []
    )
    providers = list_providers_by_type("llm") if needs_provider else []
    provider_names = [str(item.get("provider") or item.get("name") or "").strip() for item in providers]
    readiness = (
        await build_provider_availability_index(db=db, user_id=user_id, providers=provider_names)
        if needs_provider
        else {}
    )
    provider_catalog = [
        _safe_provider_catalog_item(summary, readiness.get(str(summary.get("provider") or "").lower(), {}))
        for summary in providers[:max_items]
    ]
    if not include_models or "model" not in requested:
        for item in provider_catalog:
            item.pop("models", None)

    filters = (
        await crud_context_filter.list_filters(db=db, user_id=user_id)
        if "context_filter" in requested
        else []
    )
    tools = (
        sorted(
            await get_all_available_tool_names(
                db=db,
                user_id=user_id,
                include_native_tools=False,
            )
        )
        if "tool" in requested
        else []
    )
    skill_snapshot = (
        await resolved_ai_manager_skill_catalog(
            db=db,
            user_id=user_id,
            request_metadata=request_metadata,
        )
        if "skill" in requested
        else None
    )
    skills = list(skill_snapshot.skills.values()) if skill_snapshot is not None else []
    current_id = _uuid_text(current_ai_id)

    return {
        "success": True,
        "ais": [
            {
                **_safe_profile(ai_instance),
                "is_self": str(ai_instance.ai_instance_id) == current_id,
            }
            for ai_instance in ai_instances[:max_items]
        ],
        "providers": provider_catalog,
        "filters": [
            {
                "filter_id": str(item.filter_id),
                "name": str(item.name),
                "description": coerce_optional_text(item.description) or "",
                "filter_type": str(item.filter_type),
                "scope": "system" if getattr(item, "user_id", None) is None else "user",
            }
            for item in filters[:max_items]
        ],
        "tools": tools[:max_items],
        "skills": [
            {
                "name": str(item.name),
                "display_name": coerce_optional_text(getattr(item, "display_name", None)),
                "description": coerce_optional_text(getattr(item, "description", None)) or "",
                "category": coerce_optional_text(getattr(item, "category", None)) or "uncategorized",
                "tags": list(getattr(item, "tags", None) or []),
                "version": coerce_optional_text(getattr(item, "version", None)),
                "source": str(getattr(item, "source_kind", "user")),
            }
            for item in skills[:max_items]
        ],
        "default_template": default_ai_manager_template(),
        "redaction": {
            "provider_secrets": "omitted",
            "raw_processor_config": "omitted",
            "skill_bodies": "omitted",
        },
    }


__all__ = [
    "build_ai_manager_catalog",
    "graph_processor_ids",
    "inspect_owned_ai",
    "resolve_owned_ai",
]
