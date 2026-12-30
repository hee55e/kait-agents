"""World session response flow helpers."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.metadata_persistence import sanitize_message_metadata_for_persistence


def _resolve_world_ai_instance_name(*, ai_instance: Any, ai_instance_name: str | None) -> str:
    if isinstance(ai_instance_name, str) and ai_instance_name.strip():
        return ai_instance_name.strip()

    instance_dict = getattr(ai_instance, "__dict__", None)
    if isinstance(instance_dict, dict):
        dict_name = instance_dict.get("name")
        if isinstance(dict_name, str) and dict_name.strip():
            return dict_name.strip()

    return "AI"


async def handle_world_session_response(
    *,
    request,
    ai_instance,
    ai_instance_name: str | None = None,
    full_ai_response,
    processing_time_ms: int,
    response_metadata: dict[str, Any],
    ai_interaction,
    message_persistence,
    trigger_ai_response,
    log: Any,
) -> None:
    """월드 세션 응답 처리 + 필요 시 AI-to-AI 호출."""
    resolved_ai_name = _resolve_world_ai_instance_name(
        ai_instance=ai_instance,
        ai_instance_name=ai_instance_name,
    )
    # Recheck before mention parsing because that operation reads the full
    # participant list.  The low-level append path rechecks again immediately
    # before writing so revocation cannot race terminal persistence.
    await message_persistence.require_world_session_binding(
        world_session_id=request.world_session_id,
        ai_instance_id=request.ai_instance_id,
    )
    target_id, should_trigger_ai = await ai_interaction.parse_mentions_and_route(
        full_ai_response,
        request.world_session_id,
        request.ai_instance_id,
    )

    metadata_payload = {"processing_time_ms": processing_time_ms}
    if isinstance(response_metadata, dict):
        metadata_payload.update(sanitize_message_metadata_for_persistence(response_metadata))

    await message_persistence.save_to_world_session(
        world_session_id=request.world_session_id,
        sender_id=request.ai_instance_id,
        sender_name=resolved_ai_name,
        sender_type="AI",
        content=full_ai_response,
        target_id=target_id,
        metadata=metadata_payload,
    )

    log.info(f"📌 Mention result: target_id={target_id}, should_trigger_ai={should_trigger_ai}")
    log.info(f"📌 AI Instance: {resolved_ai_name}, AI ID: {request.ai_instance_id}")
    log.info("📌 Full AI response: %s", extract_text(full_ai_response)[:200] if full_ai_response else "None")
    log.info(f"📌 Call depth: {request.metadata.get('call_depth', 0) if request.metadata else 0}")

    if not (should_trigger_ai and target_id):
        return

    log.info(f"🤖➡️🤖 AI-to-AI call detected: {resolved_ai_name} -> {target_id}")
    call_depth = request.metadata.get("call_depth", 0) if request.metadata else 0
    try:
        await trigger_ai_response(
            world_session_id=request.world_session_id,
            target_ai_id=target_id,
            caller_ai_id=request.ai_instance_id,
            caller_name=resolved_ai_name,
            message=full_ai_response,
            call_depth=call_depth + 1,
        )
    except Exception as ex:
        log.error(f"Error in _trigger_ai_response call: {ex}")
        message_len = len(extract_text(full_ai_response)) if full_ai_response else 0
        log.error(
            f"Parameters were: world_session_id={request.world_session_id}, "
            f"target_ai_id={target_id}, caller_ai_id={request.ai_instance_id}, "
            f"caller_name={resolved_ai_name}, message_len={message_len}, "
            f"call_depth={call_depth + 1}"
        )
        raise
