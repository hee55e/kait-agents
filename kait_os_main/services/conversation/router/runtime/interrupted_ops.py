from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.services.conversation.flow import build_interrupted_ai_metadata
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.core.common.path_usage_observability import record_path_usage
from kait_os_main.utils.json_utils import clone_json_value


def normalize_text(value) -> str:
    from kait_os_main.core.common.content import extract_text

    return extract_text(value or "").strip()


def _normalize_trace_text(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def normalize_sender_role(message) -> str:
    sender_type = str(getattr(message, "sender_type", "") or "").strip().lower()
    if sender_type == "ai":
        return "assistant"
    return sender_type

async def load_latest_session_message(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
):
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == user_id,
        )
        .order_by(desc(ChatMessage.message_order))
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def load_latest_reconcilable_turn_anchor(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    before_message_order: int,
):
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == user_id,
            ChatMessage.message_order < before_message_order,
        )
        .order_by(desc(ChatMessage.message_order))
    )
    result = await db.execute(stmt)
    for message in result.scalars().all():
        if normalize_sender_role(message) in {"assistant", "user"}:
            return message
    return None


async def resolve_interrupted_reconciliation_anchor(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    last_message,
):
    if last_message is None:
        return None

    last_role = normalize_sender_role(last_message)
    if last_role in {"assistant", "user"}:
        return last_message

    last_order = getattr(last_message, "message_order", None)
    if not isinstance(last_order, int):
        return last_message

    anchor = await load_latest_reconcilable_turn_anchor(
        db,
        session_id=session_id,
        user_id=user_id,
        before_message_order=last_order,
    )
    if anchor is not None:
        record_path_usage(
            "interrupted_repair_path_usage",
            "interrupted_ops.resolve_interrupted_reconciliation_anchor",
            detail="backtracked_anchor",
        )
    return anchor or last_message


def is_duplicate_interrupted_response(*, last_message, ai_ucf) -> bool:
    if last_message is None or normalize_sender_role(last_message) != "assistant":
        return False
    last_meta = last_message.message_metadata or {}
    interrupted_flag = last_meta.get("interrupted")
    if not interrupted_flag:
        return False
    return normalize_text(last_message.content) == normalize_text(ai_ucf) or bool(interrupted_flag)


async def load_latest_matching_user_message(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    before_message_order: int,
    user_ucf,
):
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == user_id,
            ChatMessage.message_order < before_message_order,
        )
        .order_by(desc(ChatMessage.message_order))
    )
    result = await db.execute(stmt)
    messages = result.scalars().all()
    target_text = normalize_text(user_ucf)
    for message in messages:
        if normalize_sender_role(message) != "user":
            continue
        if normalize_text(message.content) == target_text:
            return message
    return None


async def load_nearest_previous_user_message(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    before_message_order: int,
):
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == user_id,
            ChatMessage.message_order < before_message_order,
        )
        .order_by(desc(ChatMessage.message_order))
    )
    result = await db.execute(stmt)
    for message in result.scalars().all():
        role = normalize_sender_role(message)
        if role == "user":
            return message
        if role == "assistant":
            return None
    return None


async def try_complete_pending_user_message(
    *,
    db: AsyncSession,
    repo,
    logger,
    session_id: UUID,
    user_id: UUID,
    last_message,
    user_ucf,
    ai_ucf,
    ai_instance_id,
    user_metadata,
    ai_metadata: dict,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    processing_time_ms,
) -> bool:
    if last_message is None or normalize_sender_role(last_message) != "user":
        return False
    if normalize_text(last_message.content) != normalize_text(user_ucf):
        return False

    merged_metadata = dict(last_message.message_metadata or {})
    if user_metadata:
        merged_metadata.update(user_metadata)

    await repo.update_message(
        message_id=last_message.message_id,
        content=user_ucf,
        metadata=merged_metadata,
    )
    await repo.upsert_assistant_message(
        session_id=session_id,
        user_id=user_id,
        content=ai_ucf,
        ai_instance_id=ai_instance_id,
        ai_metadata=ai_metadata,
        canonical_turn_transcript=canonical_turn_transcript,
        processing_time_ms=processing_time_ms,
        ledger_owner_path="interrupted_ops.try_complete_pending_user_message",
    )
    await db.commit()
    record_path_usage(
        "interrupted_repair_path_usage",
        "interrupted_ops.try_complete_pending_user_message",
        detail="completed_pending_user_message",
    )
    logger.info(
        "[save_interrupted_message] Completed pending user message: session=%s",
        session_id,
    )
    return True


async def try_complete_existing_interrupted_turn(
    *,
    db: AsyncSession,
    repo,
    logger,
    session_id: UUID,
    user_id: UUID,
    last_message,
    user_ucf,
    ai_ucf,
    ai_instance_id,
    user_metadata,
    ai_metadata: dict,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    processing_time_ms,
) -> bool:
    if last_message is None or normalize_sender_role(last_message) != "assistant":
        return False

    assistant_order = getattr(last_message, "message_order", None)
    if not isinstance(assistant_order, int):
        return False

    previous_user_message = await load_latest_matching_user_message(
        db,
        session_id=session_id,
        user_id=user_id,
        before_message_order=assistant_order,
        user_ucf=user_ucf,
    )
    if previous_user_message is None:
        previous_user_message = await load_nearest_previous_user_message(
            db,
            session_id=session_id,
            user_id=user_id,
            before_message_order=assistant_order,
        )
        if previous_user_message is not None:
            record_path_usage(
                "interrupted_repair_path_usage",
                "interrupted_ops.try_complete_existing_interrupted_turn",
                detail="nearest_previous_user_fallback",
            )
    if previous_user_message is None:
        return False

    merged_metadata = dict(previous_user_message.message_metadata or {})
    if user_metadata:
        merged_metadata.update(user_metadata)

    await repo.update_message(
        message_id=previous_user_message.message_id,
        content=user_ucf,
        metadata=merged_metadata,
    )
    await repo.upsert_assistant_message(
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        message_id=last_message.message_id,
        content=ai_ucf,
        ai_metadata=ai_metadata,
        canonical_turn_transcript=canonical_turn_transcript,
        processing_time_ms=processing_time_ms,
        ledger_owner_path="interrupted_ops.try_complete_existing_interrupted_turn",
    )
    await db.commit()
    record_path_usage(
        "interrupted_repair_path_usage",
        "interrupted_ops.try_complete_existing_interrupted_turn",
        detail="reused_existing_interrupted_turn",
    )
    logger.info(
        "[save_interrupted_message] Reconciled existing interrupted turn: session=%s assistant=%s",
        session_id,
        last_message.message_id,
    )
    return True


async def save_interrupted_turn(
    *,
    repo,
    logger,
    session_id: UUID,
    user_id: UUID,
    user_message,
    user_ucf,
    ai_ucf,
    ai_instance_id,
    user_metadata,
    ai_metadata: dict,
    canonical_turn_transcript: list[dict[str, Any]] | None,
    processing_time_ms,
) -> None:
    execution_id = _normalize_trace_text((ai_metadata or {}).get("execution_id"))
    turn_id = _normalize_trace_text((ai_metadata or {}).get("turn_id"))
    if not execution_id:
        raise ValueError("Interrupted turn persistence requires execution_id-backed journal projection")

    if not user_message:
        logger.info("No user_message - appending interrupted assistant fact only")
        await append_execution_event(
            repo.db,
            execution_id=execution_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            event_type="partial_content",
            source="save_interrupted_message",
            data={
                "content": clone_json_value(ai_ucf),
                "metadata": clone_json_value(ai_metadata),
                "canonical_turn_transcript": clone_json_value(canonical_turn_transcript),
                "processing_time_ms": processing_time_ms,
            },
        )
        return

    await append_execution_event(
        repo.db,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        event_type="input_injection",
        source="save_interrupted_message",
        data={
            "user_message": clone_json_value(user_ucf),
            "metadata": clone_json_value(user_metadata or {}),
        },
    )
    await append_execution_event(
        repo.db,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        event_type="partial_content",
        source="save_interrupted_message",
        data={
            "content": clone_json_value(ai_ucf),
            "metadata": clone_json_value(ai_metadata),
            "canonical_turn_transcript": clone_json_value(canonical_turn_transcript),
            "processing_time_ms": processing_time_ms,
        },
    )
