from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import UUID

from kait_os_main.core.context.prompt_variables import quarantine_imported_prompt_references
from kait_os_main.core.memory import enqueue_ai_instance_indexing, enqueue_processor_indexing
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.services.ai.perception_pipeline_support import resolve_perception_pipeline_refs
from kait_os_main.services.ai.processor_update_support import normalize_llm_config
from kait_os_main.schemas.cognitive_architecture import AIInstanceUpdate, ProcessorUnitUpdate
from kait_os_main.services.events.trigger_loader_service import get_trigger_loader_service
from kait_os_main.services.tools.allowed_tools_reconciler import split_valid_invalid_allowed_tools


def _find_trigger_entry(node: Any, trigger_id: str) -> dict[str, Any] | None:
    if isinstance(node, dict):
        triggers = node.get("triggers")
        if isinstance(triggers, list):
            for item in triggers:
                found = _find_trigger_entry(item, trigger_id)
                if found is not None:
                    return found

        if str(node.get("trigger_id") or "").strip() == trigger_id:
            return node

        for key, value in node.items():
            if key == "triggers":
                continue
            if isinstance(value, (dict, list)):
                found = _find_trigger_entry(value, trigger_id)
                if found is not None:
                    return found

    elif isinstance(node, list):
        for item in node:
            found = _find_trigger_entry(item, trigger_id)
            if found is not None:
                return found

    return None


def _upsert_trigger_in_pipeline(pipeline: dict[str, Any] | None, trigger_payload: dict[str, Any]) -> dict[str, Any]:
    normalized_pipeline = deepcopy(pipeline or {})
    trigger_id = str(trigger_payload.get("trigger_id") or "").strip()
    if not trigger_id:
        raise ValueError("trigger materialize requires trigger_id")

    existing = _find_trigger_entry(normalized_pipeline, trigger_id)
    if existing is not None:
        existing.clear()
        existing.update(trigger_payload)
        return normalized_pipeline

    triggers = normalized_pipeline.get("triggers")
    if not isinstance(triggers, list):
        triggers = []
        normalized_pipeline["triggers"] = triggers
    triggers.append(trigger_payload)
    return normalized_pipeline


async def apply_tool_combo_to_processor(
    *,
    db,
    processor: ProcessorUnit,
    user_id,
    tool_refs: list[str],
) -> dict[str, Any]:
    valid_tools, invalid_tools = await split_valid_invalid_allowed_tools(
        tool_refs,
        db=db,
        user_id=user_id,
    )
    update = ProcessorUnitUpdate(allowed_tools=valid_tools)
    updated = await crud_cognitive_architecture.update_processor_unit(
        db=db,
        processor_id=processor.processor_id,
        processor_data=update,
        merge_jsonb=True,
    )
    await db.commit()
    await db.refresh(updated)
    await enqueue_processor_indexing(processor.processor_id, "upsert")

    channel = get_global_channel()
    if channel:
        try:
            emitter = StateEmitter(user_id=str(user_id), global_channel=channel)
            await emitter.emit_processor_event(
                action="updated",
                processor_id=str(processor.processor_id),
                data={"name": updated.name, "processor_type": updated.processor_type},
            )
        except Exception:
            pass

    return {
        "target_id": str(processor.processor_id),
        "target_type": "processor_unit",
        "applied_fields": ["allowed_tools"],
        "patch_preview": {"allowed_tools": valid_tools},
        "warnings": [] if not invalid_tools else [f"missing tools: {', '.join(invalid_tools)}"],
    }


async def apply_context_filter_combo_to_processor(
    *,
    db,
    processor: ProcessorUnit,
    user_id,
    filter_refs: list[object],
    perception_config_patch: dict[str, Any] | None,
) -> dict[str, Any]:
    resolved_pipeline = await resolve_perception_pipeline_refs(
        db,
        user_id=user_id,
        pipeline_input=filter_refs,
        raise_http=False,
    )
    update = ProcessorUnitUpdate(
        perception_pipeline=resolved_pipeline,
        perception_config=perception_config_patch or None,
    )
    updated = await crud_cognitive_architecture.update_processor_unit(
        db=db,
        processor_id=processor.processor_id,
        processor_data=update,
        merge_jsonb=True,
    )
    await db.commit()
    await db.refresh(updated)
    await enqueue_processor_indexing(processor.processor_id, "upsert")

    channel = get_global_channel()
    if channel:
        try:
            emitter = StateEmitter(user_id=str(user_id), global_channel=channel)
            await emitter.emit_processor_event(
                action="updated",
                processor_id=str(processor.processor_id),
                data={"name": updated.name, "processor_type": updated.processor_type},
            )
        except Exception:
            pass

    return {
        "target_id": str(processor.processor_id),
        "target_type": "processor_unit",
        "applied_fields": ["perception_pipeline", "perception_config"],
        "patch_preview": {
            "perception_pipeline": [str(item) for item in resolved_pipeline],
            "perception_config": perception_config_patch or {},
        },
        "warnings": [],
    }


def _flatten_template_llm_config(config_payload: dict[str, Any]) -> dict[str, Any]:
    """Convert llm_config template payload into ProcessorUnit.config shape."""
    root = dict(config_payload or {})
    nested_config = root.pop("config", None)
    if isinstance(nested_config, dict):
        root.update(nested_config)
    return root


async def apply_llm_config_to_processor(
    *,
    db,
    processor: ProcessorUnit,
    config_payload: dict[str, Any],
) -> dict[str, Any]:
    normalized = normalize_llm_config(_flatten_template_llm_config(config_payload))
    update = ProcessorUnitUpdate(config=quarantine_imported_prompt_references(normalized))
    updated = await crud_cognitive_architecture.update_processor_unit(
        db=db,
        processor_id=processor.processor_id,
        processor_data=update,
        merge_jsonb=True,
    )
    await db.commit()
    await db.refresh(updated)
    await enqueue_processor_indexing(processor.processor_id, "upsert")

    channel = get_global_channel()
    if channel:
        try:
            emitter = StateEmitter(user_id=str(processor.user_id), global_channel=channel)
            await emitter.emit_processor_event(
                action="updated",
                processor_id=str(processor.processor_id),
                data={"name": updated.name, "processor_type": updated.processor_type},
            )
        except Exception:
            pass

    return {
        "target_id": str(processor.processor_id),
        "target_type": "processor_unit",
        "applied_fields": ["config"],
        "patch_preview": {"config": normalized},
        "warnings": [],
    }


async def apply_trigger_to_ai_instance(
    *,
    db,
    ai_instance: AIInstance,
    trigger_payload: dict[str, Any],
) -> dict[str, Any]:
    next_pipeline = _upsert_trigger_in_pipeline(ai_instance.cognitive_pipeline or {}, trigger_payload)
    update = AIInstanceUpdate(cognitive_pipeline=next_pipeline)
    updated = await crud_cognitive_architecture.update_ai_instance(
        db=db,
        ai_instance_id=ai_instance.ai_instance_id,
        ai_data=update,
    )
    await db.commit()
    await db.refresh(updated)

    try:
        trigger_loader = get_trigger_loader_service()
        await trigger_loader.load_triggers_for_instance(updated)
    except Exception:
        pass

    await enqueue_ai_instance_indexing(ai_instance.ai_instance_id, "upsert")

    channel = get_global_channel()
    if channel:
        try:
            emitter = StateEmitter(user_id=str(ai_instance.user_id), global_channel=channel)
            await emitter.emit_ai_instance_event(
                action="updated",
                ai_instance_id=str(ai_instance.ai_instance_id),
                data={
                    "resource_id": str(ai_instance.ai_instance_id),
                    "name": updated.name,
                    "description": updated.description,
                    "profile_image_url": updated.profile_image_url,
                    "category": updated.category,
                    "pipeline_updated": True,
                },
            )
        except Exception:
            pass

    return {
        "target_id": str(ai_instance.ai_instance_id),
        "target_type": "ai_instance",
        "applied_fields": ["cognitive_pipeline.triggers"],
        "patch_preview": {"trigger": trigger_payload},
        "warnings": [],
    }
