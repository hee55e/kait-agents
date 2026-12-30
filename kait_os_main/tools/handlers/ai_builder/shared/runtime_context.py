from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.crud.ai import get_processor_unit
from kait_os_main.tools.handlers.base import HandlerContext
from kait_os_main.tools.tool_context import get_current_processor, get_tool_execution_context

logger = logging.getLogger(__name__)


def get_context_with_fallback(context: HandlerContext | None) -> dict[str, Any]:
    merged: dict[str, Any] = {}

    if context is not None:
        merged.update(
            {
                "db": context.db,
                "user_id": context.user_id,
                "session_id": context.session_id,
                "ai_instance_id": context.ai_instance_id,
            }
        )

        # Registry-projected extras are operation-local handler context. Merge
        # them before the process-wide fallback so one-shot authorization state
        # consumed by the Tool Gate remains visible to handler-local policy.
        # Explicit HandlerContext identity/capability fields stay authoritative.
        for key, value in (context.extras or {}).items():
            if key not in merged or merged[key] is None:
                merged[key] = value

    tool_ctx = get_tool_execution_context() or {}
    for key, value in tool_ctx.items():
        if key not in merged or merged[key] is None:
            merged[key] = value

    return merged


def _safe_coerce_uuid_attr(obj: Any, attr_name: str) -> UUID | None:
    if obj is None:
        return None
    try:
        return coerce_uuid(getattr(obj, attr_name, None))
    except Exception as exc:
        logger.debug("[RuntimeContext] Failed to read current_processor.%s safely: %s", attr_name, exc)
        return None


async def resolve_active_processor(context: dict[str, Any], user_id: UUID) -> tuple[Any | None, str | None]:
    processor_id = coerce_uuid(context.get("processor_id"))
    current_processor = get_current_processor()
    db = context.get("db")
    current_processor_id = _safe_coerce_uuid_attr(current_processor, "processor_id")
    current_processor_user_id = _safe_coerce_uuid_attr(current_processor, "user_id")

    # DB 세션이 있으면 항상 DB를 SSOT로 사용해 processor를 재해석한다.
    # 격리 세션 전환 시 stale current_processor 접근으로 MissingGreenlet이 발생할 수 있다.
    if db is not None:
        target_processor_id = processor_id or current_processor_id
        if target_processor_id is None:
            return None, "현재 실행 중인 processor_id를 찾을 수 없습니다."

        processor = await get_processor_unit(db, target_processor_id)
        if not processor:
            return None, f"프로세서를 찾을 수 없습니다: {target_processor_id}"

        proc_user_id = coerce_uuid(getattr(processor, "user_id", None))
        if proc_user_id != user_id:
            return None, "현재 사용자 소유의 프로세서만 접근할 수 있습니다."

        if (
            processor_id is not None
            and current_processor_id is not None
            and current_processor_id != processor_id
        ):
            logger.debug(
                "[RuntimeContext] processor_id mismatch: current=%s context=%s. Using context processor from DB.",
                current_processor_id,
                processor_id,
            )
        return processor, None

    # DB가 없으면 current_processor fallback만 사용한다.
    if current_processor is None or current_processor_id is None:
        if processor_id is None:
            return None, "현재 실행 중인 processor_id를 찾을 수 없습니다."
        return None, "프로세서 정보를 재확인할 수 없습니다."

    if processor_id is not None and current_processor_id != processor_id:
        return None, "현재 실행 중인 processor_id와 요청 processor_id가 일치하지 않습니다."

    if current_processor_user_id is not None and current_processor_user_id != user_id:
        return None, "현재 프로세서의 소유자 정보가 현재 사용자와 일치하지 않습니다."

    return current_processor, None
