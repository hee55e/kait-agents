from __future__ import annotations

import copy
from typing import Any, Callable
from uuid import UUID

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.cognitive_architecture import (
    AIInstanceUpdate,
    normalize_trigger_config,
    normalize_trigger_type,
)
from kait_os_main.services.events.trigger_loader_service import get_trigger_loader_service


async def notify_execution_cancellations(
    *,
    execution_ids: list[str],
    reason: str,
    logger,
    event_bus_factory: Callable[[], Any],
    inprocess_task_getter: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    attempted_count = len(execution_ids)
    result: dict[str, Any] = {
        "success": True,
        "attempted_count": attempted_count,
        "published_count": 0,
        "failed_count": 0,
    }
    if not execution_ids:
        return result

    delivery_error = False

    try:
        bus = event_bus_factory()
        async with bus:
            for execution_id in execution_ids:
                try:
                    await bus.publish(
                        execution_id,
                        {
                            "event": "cancel_requested",
                            "data": {"reason": reason},
                        },
                    )
                    result["published_count"] += 1
                except Exception as exc:
                    result["failed_count"] += 1
                    logger.warning(
                        "[ConversationRouter] Failed to publish cancel_requested event: exception_type=%s",
                        exc.__class__.__name__,
                    )
    except Exception as exc:
        result["failed_count"] = attempted_count - result["published_count"]
        delivery_error = True
        logger.warning(
            "[ConversationRouter] Failed to initialize cancel_requested delivery: exception_type=%s",
            exc.__class__.__name__,
        )

    if result["failed_count"] or delivery_error:
        result.update(
            {
                "success": False,
                "reason": "cancellation_notification_delivery_failed",
                "partial": result["published_count"] > 0,
            }
        )

    _ = inprocess_task_getter

    # Do not directly asyncio-cancel local in-process tasks here. The
    # ExecutionRunner consumes the cancel_requested event above and owns the
    # ordered save-stop flush. Direct task.cancel() can interrupt a provider
    # stream before partial assistant progress is journaled.
    return result


async def cleanup_session_bound_triggers(
    *,
    db,
    user_id: UUID,
    session_id: UUID,
    logger,
    trigger_loader_factory: Callable[[], Any] = get_trigger_loader_service,
) -> dict[str, int]:
    """세션 삭제 시 해당 세션에 고정된 트리거 바인딩을 제거하고 비활성화한다."""
    session_key = str(session_id)
    affected_ai_count = 0
    disabled_trigger_count = 0
    stripped_binding_count = 0

    ai_instances = await crud_cognitive_architecture.list_ai_instances(db, user_id)
    if not ai_instances:
        return {
            "affected_ai_count": 0,
            "disabled_trigger_count": 0,
            "stripped_binding_count": 0,
        }

    loader = trigger_loader_factory()

    for ai_instance in ai_instances:
        pipeline = copy.deepcopy(getattr(ai_instance, "cognitive_pipeline", {}) or {})
        if not isinstance(pipeline, dict):
            continue

        trigger_entries = pipeline.get("triggers")
        if not isinstance(trigger_entries, list) or not trigger_entries:
            continue

        changed = False
        for index, raw_entry in enumerate(trigger_entries):
            if not isinstance(raw_entry, dict):
                continue

            trigger_type = normalize_trigger_type(raw_entry.get("type"))
            normalized_config = normalize_trigger_config(trigger_type, raw_entry.get("config"))
            payload_raw = normalized_config.get("input_payload")
            payload = dict(payload_raw) if isinstance(payload_raw, dict) else {}

            config_session_id = str(normalized_config.get("session_id") or "").strip()
            payload_session_id = str(payload.get("session_id") or "").strip()
            if config_session_id != session_key and payload_session_id != session_key:
                continue

            if config_session_id == session_key:
                normalized_config.pop("session_id", None)
                stripped_binding_count += 1
            if payload_session_id == session_key:
                payload.pop("session_id", None)
                stripped_binding_count += 1

            normalized_config["input_payload"] = payload
            next_entry: dict[str, Any] = dict(raw_entry)
            next_entry["config"] = normalized_config
            if bool(next_entry.get("enabled", True)):
                next_entry["enabled"] = False
                disabled_trigger_count += 1

            trigger_entries[index] = next_entry
            changed = True

        if not changed:
            continue

        updated_instance = await crud_cognitive_architecture.update_ai_instance(
            db=db,
            ai_instance_id=ai_instance.ai_instance_id,
            ai_data=AIInstanceUpdate(cognitive_pipeline=pipeline),
        )
        if updated_instance is None:
            continue

        affected_ai_count += 1
        try:
            await loader.load_triggers_for_instance(updated_instance)
        except Exception as exc:
            logger.warning(
                "[ConversationRouter] Failed to reload triggers during session cleanup for AI %s: %s",
                ai_instance.ai_instance_id,
                exc,
            )

    return {
        "affected_ai_count": affected_ai_count,
        "disabled_trigger_count": disabled_trigger_count,
        "stripped_binding_count": stripped_binding_count,
    }


