"""Capture and retrieve private output owned by a Personal conversation."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import PurePosixPath
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from kait_os_main.core.common.session_history_read_model import has_explicit_terminal_assistant_finality
from kait_os_main.core.execution.semantic_durable_ledger import JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED
from kait_os_main.core.sessions.personal.session_binding import (
    PersonalSessionBindingError,
    require_personal_session_binding,
)
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.conversation_result import ConversationResult
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.schemas.chat_memory import ChatMessageResponse, ChatMessageResult

MAX_MANUAL_BYTES = 65_536
MAX_RESULT_BYTES = 8 * 1024 * 1024
MAX_TURN_BYTES = 16 * 1024 * 1024
MAX_TURN_FILES = 6
TEXT_MEDIA = frozenset({"text/plain", "text/markdown", "text/csv", "application/json"})
IMAGE_MEDIA = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class ResultNotFoundError(Exception):
    pass


class ResultConflictError(Exception):
    pass


def describe_result(row: ConversationResult) -> ChatMessageResult:
    return ChatMessageResult(id=row.result_id, filename=row.filename, media_type=row.media_type, byte_count=row.byte_count)


def is_result_message(message: ChatMessage | ChatMessageResponse) -> bool:
    metadata = message.message_metadata or {}
    return (
        message.sender_type.split(":", 1)[0] in {"ai", "assistant"}
        and message.tool_call_id is None
        and metadata.get("user_visible_projection") is not False
        and metadata.get("is_meta") is not True
        and metadata.get("visibility") != "model_context"
        and has_explicit_terminal_assistant_finality(metadata)
    )


async def require_result_message(db: AsyncSession, message: ChatMessage, *, user_id: UUID) -> None:
    if message.user_id != user_id or not is_result_message(message):
        raise ResultNotFoundError
    try:
        await require_personal_session_binding(
            db, session_id=message.session_id, user_id=user_id, ai_instance_id=message.ai_instance_id,
        )
    except PersonalSessionBindingError as exc:
        raise ResultNotFoundError from exc


def _plain_filename(filename: str) -> str:
    try:
        filename.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Use a valid UTF-8 filename.") from exc
    if (not filename or filename != filename.strip() or len(filename) > 160 or filename in {".", ".."}
        or any(c in filename for c in "/\\:") or any(ord(c) < 32 or ord(c) == 127 for c in filename)):
        raise ValueError("Use a plain filename, without a path.")
    return PurePosixPath(filename).suffix.lower()


def classify_payload(filename: str, payload: bytes) -> str:
    suffix = _plain_filename(filename)
    if not 0 < len(payload) <= MAX_RESULT_BYTES:
        raise ValueError("Results must contain 1 byte to 8 MiB per file.")
    text_type = {".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv", ".json": "application/json"}.get(suffix)
    if text_type and b"\0" not in payload:
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError:
            pass  # Download the original; do not reinterpret its encoding.
        else:
            return text_type
    if suffix == ".png" and payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if suffix in {".jpg", ".jpeg"} and payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if suffix == ".gif" and payload.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if suffix == ".webp" and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    if suffix == ".pdf" and payload.startswith(b"%PDF-"):
        return "application/pdf"
    return "application/octet-stream"


async def publish_text_result(
    db: AsyncSession, message: ChatMessage, *, user_id: UUID, filename: str, text: str,
) -> ChatMessageResult:
    await require_result_message(db, message, user_id=user_id)
    try:
        payload = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Result must be valid UTF-8.") from exc
    if not 0 < len(payload) <= MAX_MANUAL_BYTES or "\0" in text:
        raise ValueError("Result must contain 1 to 65536 UTF-8 bytes and no NUL.")
    if _plain_filename(filename) not in {".txt", ".md"}:
        raise ValueError("Use a plain .txt or .md filename, without a path.")
    digest = sha256(payload).hexdigest()
    # Old rows have random result IDs. New manual slots have a deterministic key.
    manual = select(ConversationResult).where(
        ConversationResult.message_id == message.message_id, ConversationResult.kind == "manual",
    )
    existing = await db.scalar(manual)
    if existing is None:
        row = ConversationResult(
            message_id=message.message_id, result_id=uuid5(NAMESPACE_URL, f"kait:manual-result:{message.message_id}"),
            filename=filename, media_type=classify_payload(filename, payload),
            content_sha256=digest, byte_count=len(payload), payload=payload, kind="manual",
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
            return describe_result(row)
        except IntegrityError:
            existing = await db.scalar(manual)
            if existing is None:
                raise
    if existing.filename != filename or existing.content_sha256 != digest:
        raise ResultConflictError
    return describe_result(existing)


async def read_result(
    db: AsyncSession, message: ChatMessage, *, user_id: UUID, result_id: UUID,
) -> tuple[ChatMessageResult, bytes]:
    await require_result_message(db, message, user_id=user_id)
    row = await db.scalar(select(ConversationResult).where(
        ConversationResult.result_id == result_id, ConversationResult.message_id == message.message_id,
    ))
    if row is None:
        raise ResultNotFoundError
    payload = row.payload
    if len(payload) != row.byte_count or sha256(payload).hexdigest() != row.content_sha256:
        raise ResultConflictError
    return describe_result(row), payload


async def describe_message_results(
    db: AsyncSession, *, user_id: UUID, session_id: UUID, message_ids: set[UUID],
) -> dict[UUID, list[ChatMessageResult]]:
    if not message_ids:
        return {}
    rows = await db.execute(
        select(ConversationResult.message_id, ConversationResult.result_id, ConversationResult.filename,
               ConversationResult.media_type, ConversationResult.byte_count)
        .join(ChatMessage, ChatMessage.message_id == ConversationResult.message_id)
        .where(ChatMessage.user_id == user_id, ChatMessage.session_id == session_id,
               ConversationResult.message_id.in_(message_ids))
        # Preserve the previous manual result as the legacy first item.
        .order_by(ConversationResult.kind.desc(), ConversationResult.filename, ConversationResult.result_id)
    )
    grouped: dict[UUID, list[ChatMessageResult]] = {}
    for message_id, result_id, filename, media_type, byte_count in rows:
        grouped.setdefault(message_id, []).append(
            ChatMessageResult(id=result_id, filename=filename, media_type=media_type, byte_count=byte_count),
        )
    return grouped


async def _lock_execution(db: AsyncSession, execution_id: UUID) -> ExecutionState | None:
    return await db.scalar(select(ExecutionState).where(ExecutionState.execution_id == execution_id).with_for_update())


async def stage_result(
    db: AsyncSession, *, execution_id: UUID, user_id: UUID, ai_instance_id: UUID, session_id: UUID,
    filename: str, payload: bytes,
) -> ChatMessageResult:
    media = classify_payload(filename, payload)
    execution = await _lock_execution(db, execution_id)
    if (execution is None or execution.status != "running"
        or (execution.user_id, execution.ai_instance_id, execution.session_id) != (user_id, ai_instance_id, session_id)):
        raise ResultNotFoundError
    try:
        await require_personal_session_binding(db, session_id=session_id, user_id=user_id, ai_instance_id=ai_instance_id)
    except PersonalSessionBindingError as exc:
        raise ResultNotFoundError from exc
    if await db.scalar(select(ExecutionEventJournal.seq).where(
        ExecutionEventJournal.execution_id == execution_id,
        ExecutionEventJournal.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
    ).limit(1)) is not None:
        raise ResultNotFoundError
    digest = sha256(payload).hexdigest()
    key = uuid5(NAMESPACE_URL, f"kait:automatic-result:{execution_id}:{filename}:{digest}")
    await db.execute(delete(ConversationResult).where(
        ConversationResult.execution_id == execution_id, ConversationResult.staged_until <= datetime.now(UTC),
    ))
    existing = await db.get(ConversationResult, key)
    if existing is not None:
        return describe_result(existing)
    sizes = (await db.scalars(select(ConversationResult.byte_count).where(
        ConversationResult.execution_id == execution_id,
    ))).all()
    if len(sizes) >= MAX_TURN_FILES or sum(sizes) + len(payload) > MAX_TURN_BYTES:
        raise ValueError("At most 6 files and 16 MiB may be delivered in a single turn.")
    row = ConversationResult(
        result_id=key, execution_id=execution_id, filename=filename, media_type=media,
        content_sha256=digest, byte_count=len(payload), payload=payload, kind="automatic",
        staged_until=datetime.now(UTC) + timedelta(hours=24),
    )
    db.add(row)
    await db.flush()
    return describe_result(row)


async def settle_staged_results(
    db: AsyncSession, *, execution_id: UUID, user_id: UUID, ai_instance_id: UUID, session_id: UUID,
    completed_message_id: UUID | None,
) -> None:
    # Share the producer's execution lock before checking for staged rows so a
    # concurrent producer cannot slip between the check and terminal commit.
    pending = select(ConversationResult).options(defer(ConversationResult.payload)).where(
        ConversationResult.execution_id == execution_id,
    )
    execution = await _lock_execution(db, execution_id)
    if (execution is None
        or (execution.user_id, execution.ai_instance_id, execution.session_id) != (user_id, ai_instance_id, session_id)):
        raise ResultNotFoundError
    rows = (await db.scalars(pending)).all()
    if not rows:
        return
    message = await db.get(ChatMessage, completed_message_id) if completed_message_id is not None else None
    if message is not None:
        if (message.session_id, message.ai_instance_id, message.user_id) != (session_id, ai_instance_id, user_id):
            raise ResultNotFoundError
        if is_result_message(message):
            await require_result_message(db, message, user_id=user_id)
        else:
            message = None
    now = datetime.now(UTC)
    for row in rows:
        expires = row.staged_until
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if message is None or expires <= now:
            await db.delete(row)
        else:
            row.message_id = message.message_id
            row.execution_id = None
            row.staged_until = None
    await db.flush()


async def purge_expired_staged_results(db: AsyncSession) -> int:
    now = datetime.now(UTC)
    keys = select(ConversationResult.result_id).where(
        ConversationResult.staged_until <= now,
    ).order_by(ConversationResult.staged_until).limit(128)
    result = await db.execute(delete(ConversationResult).where(
        ConversationResult.result_id.in_(keys), ConversationResult.staged_until <= now,
    ))
    return result.rowcount
