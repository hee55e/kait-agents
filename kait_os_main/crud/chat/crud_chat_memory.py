# 파일명: crud/crud_chat_memory.py
# KAIT AI OS - 3단계 기억 모델: 일화 기억 CRUD

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, asc, delete, desc, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.core.common.metadata_persistence import sanitize_message_metadata_for_persistence
from kait_os_main.core.common.session_compaction_summary_prompt import is_compaction_summary_payload
from kait_os_main.core.common.session_turn_search_projection import (
    capture_session_turn_search_row_refs,
    delete_session_turn_search_projection_for_rows,
    delete_session_turn_search_projection_for_session,
    refresh_session_turn_search_projection_for_message,
)
from kait_os_main.core.execution.long_input_policy import LONG_INPUT_MANIFEST_KEY
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.schemas.chat_memory import ChatMessageCreate, ChatSessionSummary, ConversationHistory


class LongInputMessageEditConflict(RuntimeError):
    """Content-only mutation cannot preserve an immutable long-input manifest."""

    code = "long_input_message_revision_required"


async def create_message(
    db: AsyncSession, ai_instance_id: UUID, user_id: UUID, message_data: ChatMessageCreate
) -> ChatMessage:
    """새로운 채팅 메시지를 생성합니다."""
    # ai_instance_id와 user_id는 URL 파라미터로 받으므로 exclude하여 명시적으로 설정
    data = message_data.model_dump(exclude={"ai_instance_id", "user_id"})
    if isinstance(data.get("message_metadata"), dict):
        data["message_metadata"] = sanitize_message_metadata_for_persistence(data["message_metadata"])

    db_message = ChatMessage(**data, ai_instance_id=ai_instance_id, user_id=user_id)
    db.add(db_message)
    await db.flush()
    await db.refresh(db_message)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return db_message


async def get_messages_for_session(
    db: AsyncSession,
    session_id: UUID,
    limit: int | None = None,
    offset: int = 0,
    user_id: UUID | None = None,  # 사용자 격리를 위한 필터 추가
) -> list[ChatMessage]:
    """특정 세션의 모든 메시지를 시간순으로 반환합니다.

    IMPORTANT: user_id를 제공하면 해당 사용자의 메시지만 반환 (세션 격리)
    """
    conditions = [ChatMessage.session_id == session_id]
    if user_id:
        conditions.append(ChatMessage.user_id == user_id)

    query = select(ChatMessage).where(*conditions).order_by(asc(ChatMessage.message_order))

    if limit:
        query = query.limit(limit).offset(offset)

    result = await db.execute(query)
    return result.scalars().all()


async def get_conversation_history(
    db: AsyncSession, session_id: UUID, user_id: UUID | None = None
) -> ConversationHistory | None:
    """특정 세션의 전체 대화 히스토리를 ConversationHistory 객체로 반환합니다.

    Args:
        db: 데이터베이스 세션
        session_id: 세션 ID
        user_id: 사용자 ID (제공 시 해당 사용자의 메시지만 반환하여 세션 격리)

    Returns:
        ConversationHistory 객체 또는 None
    """
    messages = await get_messages_for_session(db, session_id, user_id=user_id)

    if not messages:
        return None

    # 세션 요약 생성
    first_message = messages[0]
    last_message = messages[-1]
    duration_minutes = (last_message.timestamp - first_message.timestamp).total_seconds() / 60

    summary = ChatSessionSummary(
        session_id=session_id,
        ai_instance_id=first_message.ai_instance_id,
        user_id=first_message.user_id,
        message_count=len(messages),
        first_message_time=first_message.timestamp,
        last_message_time=last_message.timestamp,
        session_duration_minutes=duration_minutes,
        topics_discussed=[],  # Future: AI-powered topic extraction (requires NLP model)
    )

    return ConversationHistory(session_id=session_id, messages=messages, summary=summary)


async def get_recent_messages_for_session(
    db: AsyncSession, session_id: UUID, recent_count: int = 10
) -> list[ChatMessage]:
    """특정 세션의 최근 N개 메시지를 반환합니다."""
    query = (
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(desc(ChatMessage.message_order))
        .limit(recent_count)
    )

    result = await db.execute(query)
    messages = result.scalars().all()
    return list(reversed(messages))  # 시간순으로 정렬


async def get_sessions_for_ai_instance(
    db: AsyncSession,
    ai_instance_id: UUID,
    user_id: UUID = None,
    days_back: int | None = None,
    limit: int | None = None,
    offset: int | None = None,
    *,
    pinned_first: bool = False,
) -> list[UUID]:
    """특정 AI 인스턴스의 세션 ID 목록을 최신순으로 반환합니다.

    기본값은 기간/개수 제한이 없으며, 필요할 때만 days_back/limit/offset 필터를 적용합니다.
    ``pinned_first=True``면 소유자가 고정한 세션을 최신 메시지 시각과 무관하게 먼저 반환합니다.
    """

    # PostgreSQL에서 DISTINCT + ORDER BY 문제 해결을 위해 서브쿼리 사용
    subquery = select(ChatMessage.session_id, func.max(ChatMessage.timestamp).label("latest_timestamp")).where(
        ChatMessage.ai_instance_id == ai_instance_id
    )

    if days_back is not None and days_back > 0:
        # 데이터베이스 timestamp는 timezone-naive이므로 UTC timezone 제거
        cutoff_date = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days_back)
        subquery = subquery.where(ChatMessage.timestamp >= cutoff_date)

    # 사용자 필터링 추가 (선택적)
    if user_id:
        subquery = subquery.where(ChatMessage.user_id == user_id)

    subquery = subquery.group_by(ChatMessage.session_id).subquery()

    if pinned_first:
        # Pinned sessions must survive page boundaries, so ordering belongs in the
        # query rather than in a client-side sort of one page.
        pinned_flag = func.coalesce(ChatSession.is_pinned, False)
        query = (
            select(subquery.c.session_id)
            .outerjoin(ChatSession, ChatSession.session_id == subquery.c.session_id)
            .order_by(
                desc(pinned_flag),
                desc(ChatSession.pinned_at),
                desc(subquery.c.latest_timestamp),
            )
        )
    else:
        query = select(subquery.c.session_id).order_by(desc(subquery.c.latest_timestamp))
    if offset is not None and offset > 0:
        query = query.offset(offset)
    if limit is not None and limit > 0:
        query = query.limit(limit)

    result = await db.execute(query)
    return result.scalars().all()


async def get_session_summary(db: AsyncSession, session_id: UUID) -> ChatSessionSummary | None:
    """특정 세션의 요약 정보를 반환합니다."""
    # 세션 통계 쿼리
    stats_query = (
        select(
            func.count(ChatMessage.message_id).label("message_count"),
            func.min(ChatMessage.timestamp).label("first_time"),
            func.max(ChatMessage.timestamp).label("last_time"),
            ChatMessage.ai_instance_id,
            ChatMessage.user_id,
        )
        .where(ChatMessage.session_id == session_id)
        .group_by(ChatMessage.ai_instance_id, ChatMessage.user_id)
    )

    result = await db.execute(stats_query)
    stats = result.first()

    if not stats:
        return None

    duration_minutes = (stats.last_time - stats.first_time).total_seconds() / 60

    return ChatSessionSummary(
        session_id=session_id,
        ai_instance_id=stats.ai_instance_id,
        user_id=stats.user_id,
        message_count=stats.message_count,
        first_message_time=stats.first_time,
        last_message_time=stats.last_time,
        session_duration_minutes=duration_minutes,
        topics_discussed=[],
    )


async def get_sessions_summaries_batch(
    db: AsyncSession, session_ids: list[UUID], user_id: UUID
) -> dict[UUID, dict[str, Any]]:
    """
    배치로 여러 세션의 요약 정보를 한 번에 조회합니다 (N+1 최적화).

    Returns:
        Dict[session_id, {message_count, last_message_time, duration_minutes, name, summary, user_id}]
    """
    if not session_ids:
        return {}

    # 메시지 통계 집계 (subquery)
    stats_subquery = (
        select(
            ChatMessage.session_id,
            ChatMessage.ai_instance_id,
            ChatMessage.user_id,
            func.count(ChatMessage.message_id).label("message_count"),
            func.min(ChatMessage.timestamp).label("first_time"),
            func.max(ChatMessage.timestamp).label("last_time"),
        )
        .where(and_(ChatMessage.session_id.in_(session_ids), ChatMessage.user_id == user_id))
        .group_by(ChatMessage.session_id, ChatMessage.ai_instance_id, ChatMessage.user_id)
    ).subquery()

    # ChatSession과 LEFT JOIN
    query = (
        select(
            stats_subquery.c.session_id,
            stats_subquery.c.user_id,
            stats_subquery.c.message_count,
            stats_subquery.c.first_time,
            stats_subquery.c.last_time,
            ChatSession.name,
            ChatSession.summary,
            ChatSession.updated_at,
            ChatSession.is_pinned,
            ChatSession.pinned_at,
        )
        .select_from(stats_subquery)
        .outerjoin(ChatSession, ChatSession.session_id == stats_subquery.c.session_id)
    )

    result = await db.execute(query)
    rows = result.all()

    summaries = {}
    for row in rows:
        duration_minutes = 0
        if row.first_time and row.last_time:
            duration_minutes = (row.last_time - row.first_time).total_seconds() / 60

        summaries[row.session_id] = {
            "user_id": row.user_id,
            "message_count": row.message_count,
            "last_message_time": row.last_time,
            "duration_minutes": round(duration_minutes, 2),
            "name": row.name,
            "summary": row.summary,
            "updated_at": row.updated_at,
            "is_pinned": bool(row.is_pinned),
            "pinned_at": row.pinned_at,
        }

    return summaries


async def delete_session_messages(db: AsyncSession, session_id: UUID) -> int:
    """특정 세션의 모든 메시지를 삭제합니다."""
    result = await db.execute(delete(ChatMessage).where(ChatMessage.session_id == session_id))
    await db.flush()
    # The derived search projection stores verbatim turn text. Deleting only the
    # chat rows would leave that text searchable, so it is removed in the same
    # transaction rather than left to a later reconciliation pass.
    await delete_session_turn_search_projection_for_session(db, session_id=session_id)
    # Note: Caller (router/service) is responsible for commit/rollback
    return result.rowcount


async def update_message_content(db: AsyncSession, message_id: UUID, user_id: UUID, new_content: str) -> bool:
    res = await db.execute(select(ChatMessage).where(ChatMessage.message_id == message_id))
    msg = res.scalar_one_or_none()
    if not msg:
        return False
    # 사용자는 자신의 메시지와 같은 세션의 AI 메시지를 수정할 수 있음
    if msg.sender_type == "user":
        # 사용자 메시지는 자신의 것만 수정 가능
        if msg.user_id != user_id:
            return False
    else:
        # AI 메시지는 같은 세션의 사용자만 수정 가능
        # 세션의 다른 메시지 확인하여 권한 체크
        user_msg_res = await db.execute(
            select(ChatMessage).where(ChatMessage.session_id == msg.session_id, ChatMessage.user_id == user_id).limit(1)
        )
        if not user_msg_res.scalar_one_or_none():
            return False

    metadata = msg.message_metadata if isinstance(msg.message_metadata, dict) else {}
    if LONG_INPUT_MANIFEST_KEY in metadata:
        from kait_os_main.services.conversation.long_input_assets import (
            revise_message_bound_long_input_asset,
        )

        await revise_message_bound_long_input_asset(
            message=msg,
            new_text=new_content,
            db=db,
            user_id=user_id,
        )
        await refresh_session_turn_search_projection_for_message(db, message=msg)
        return True

    msg.content = new_content
    await db.flush()
    await refresh_session_turn_search_projection_for_message(db, message=msg)
    # Note: Caller (router/service) is responsible for commit/rollback
    return True


async def delete_message(db: AsyncSession, message_id: UUID, user_id: UUID) -> dict[str, Any]:
    """
    개별 메시지 삭제

    Args:
        db: 데이터베이스 세션
        message_id: 삭제할 메시지 ID
        user_id: 요청한 사용자 ID

    Returns:
        삭제 결과 정보
    """
    res = await db.execute(select(ChatMessage).where(ChatMessage.message_id == message_id))
    msg = res.scalar_one_or_none()
    if not msg:
        return {"deleted": False, "reason": "Message not found"}
    if msg.user_id != user_id:
        return {"deleted": False, "reason": "Permission denied"}

    metadata = msg.message_metadata if isinstance(msg.message_metadata, dict) else {}
    deleted_session_compaction_summary = is_compaction_summary_payload(
        metadata=metadata,
        content=msg.content,
    )
    # Captured before deletion: the derived search documents are located by trace
    # metadata and message order, which are no longer readable once the row is gone.
    search_row_refs = capture_session_turn_search_row_refs([msg])
    session_id = msg.session_id

    # 메시지 삭제
    await db.delete(msg)
    # Flushed before the projection delete: that delete runs inside a savepoint, and
    # a savepoint rollback must not be able to undo the chat-row deletion.
    await db.flush()
    await delete_session_turn_search_projection_for_rows(db, session_id=session_id, refs=search_row_refs)
    # Note: Caller (router/service) is responsible for commit/rollback

    return {
        "deleted": True,
        "deleted_count": 1,
        "delete_scope": "message",
        "turn_deleted": False,
        "message_id": str(message_id),
        "session_id": str(msg.session_id) if msg.session_id else None,
        "message_type": msg.sender_type,
        "deleted_session_compaction_summary": deleted_session_compaction_summary,
    }


def _normalize_turn_trace_value(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def _build_turn_selector(row: ChatMessage | None) -> tuple[tuple[str, str], ...] | None:
    if row is None:
        return None
    metadata = row.message_metadata if isinstance(row.message_metadata, dict) else {}
    selector: list[tuple[str, str]] = []
    for key in ("trace_key", "turn_id", "execution_id"):
        normalized = _normalize_turn_trace_value(metadata.get(key))
        if normalized:
            selector.append((key, normalized))
    return tuple(selector) if selector else None


def _is_turn_output_row(row: ChatMessage | None) -> bool:
    if row is None:
        return False
    return str(row.sender_type or "").strip().lower() in {"assistant", "tool", "ai", "function"}


def _collect_turn_output_start(rows: list[ChatMessage], pivot_index: int) -> int:
    selector = _build_turn_selector(rows[pivot_index])
    start_index = pivot_index
    while start_index > 0:
        previous = rows[start_index - 1]
        if not _is_turn_output_row(previous):
            break
        if selector and _build_turn_selector(previous) != selector:
            break
        start_index -= 1
    return start_index


def _collect_turn_output_end(rows: list[ChatMessage], start_index: int) -> int:
    if start_index >= len(rows) or not _is_turn_output_row(rows[start_index]):
        return start_index

    selector = _build_turn_selector(rows[start_index])
    end_index = start_index
    while end_index < len(rows):
        current = rows[end_index]
        if not _is_turn_output_row(current):
            break
        if selector and _build_turn_selector(current) != selector:
            break
        end_index += 1
    return end_index


async def delete_conversation_turn(db: AsyncSession, message_id: UUID, user_id: UUID) -> dict[str, Any]:
    """
    대화 턴 전체 삭제 (사용자 메시지 + AI 응답)

    Args:
        db: 데이터베이스 세션
        message_id: 삭제할 메시지 ID (사용자 또는 AI 메시지)
        user_id: 요청한 사용자 ID

    Returns:
        삭제 결과 정보
    """
    res = await db.execute(select(ChatMessage).where(ChatMessage.message_id == message_id))
    msg = res.scalar_one_or_none()

    if not msg:
        return {"deleted": False, "reason": "Message not found"}

    if msg.user_id != user_id:
        return {"deleted": False, "reason": "Permission denied"}

    session_id = msg.session_id

    session_rows = await get_messages_for_session(db, session_id, user_id=user_id)
    target_index = next(
        (index for index, row in enumerate(session_rows) if row.message_id == msg.message_id),
        -1,
    )
    if target_index < 0:
        return {"deleted": False, "reason": "Message not found"}

    sender_type = str(msg.sender_type or "").strip().lower()
    start_index = target_index
    end_index = target_index + 1

    if sender_type == "user":
        first_output_index = target_index + 1
        end_index = _collect_turn_output_end(session_rows, first_output_index)
    elif _is_turn_output_row(msg):
        output_start = _collect_turn_output_start(session_rows, target_index)
        output_end = _collect_turn_output_end(session_rows, output_start)
        start_index = output_start
        if output_start > 0:
            previous = session_rows[output_start - 1]
            if str(previous.sender_type or "").strip().lower() == "user" and previous.user_id == user_id:
                start_index = output_start - 1
        end_index = output_end

    messages_to_delete = session_rows[start_index:end_index]
    if not messages_to_delete:
        messages_to_delete = [msg]

    # Captured before deletion: the derived search documents are located by trace
    # metadata and message order, which are no longer readable once the rows are gone.
    search_row_refs = capture_session_turn_search_row_refs(list(messages_to_delete))

    # 3. 메시지 삭제
    deleted_count = 0
    for message in messages_to_delete:
        await db.delete(message)
        deleted_count += 1

    # Flushed before the projection delete: that delete runs inside a savepoint, and
    # a savepoint rollback must not be able to undo the chat-row deletions.
    await db.flush()
    await delete_session_turn_search_projection_for_rows(db, session_id=session_id, refs=search_row_refs)
    # Note: Caller (router/service) is responsible for commit/rollback

    return {
        "deleted": True,
        "deleted_count": deleted_count,
        "delete_scope": "turn",
        "message_id": str(message_id),
        "session_id": str(session_id),
        "turn_deleted": True,
    }


async def get_next_message_order(db: AsyncSession, session_id: UUID) -> int:
    """세션의 다음 메시지 순서 번호를 반환합니다."""
    query = select(func.max(ChatMessage.message_order)).where(ChatMessage.session_id == session_id)
    result = await db.execute(query)
    max_order = result.scalar()
    return (max_order or 0) + 1
