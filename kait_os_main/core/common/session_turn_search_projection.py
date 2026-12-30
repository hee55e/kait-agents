"""Turn-level local search projection helpers.

This module creates a derived PostgreSQL-searchable document from durable
projected chat rows. It deliberately does not call embeddings/vector services.
Conversation history authority remains canonical_turn_transcript/projected
chat_messages/journal recovery; this is a read-model/search optimization only.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypedDict, cast
from uuid import UUID

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import extract_text
from kait_os_main.db_models.models import ChatMessage, SessionTurnSearchDocument
from kait_os_main.utils.json_utils import JSONValue, clone_json_value, safe_json_dumps, to_json_compatible
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)

SOURCE_VERSION = "v1"
SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS = {
    "body_text": 24000,
    "tool_text": 12000,
    "search_text": 36000,
}
_MAX_BODY_CHARS = SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS["body_text"]
_MAX_TOOL_CHARS = SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS["tool_text"]
_MAX_SEARCH_CHARS = SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS["search_text"]


class SessionTurnSearchMetadata(TypedDict):
    source: str
    source_version: str
    row_count: int
    bounded: bool
    text_complete: bool
    truncated_fields: list[str]
    char_limits: dict[str, int]


@dataclass(slots=True)
class SessionTurnSearchProjection:
    document_key: str
    user_id: UUID
    session_id: UUID
    ai_instance_id: UUID | None
    turn_id: str | None
    execution_id: str | None
    trace_key: str | None
    first_message_id: UUID | None
    anchor_message_id: UUID | None
    first_message_order: int | None
    last_message_order: int | None
    first_message_timestamp: datetime | None
    last_message_timestamp: datetime | None
    anchor_message_timestamp: datetime | None
    search_text: str
    body_text: str
    tool_text: str
    sender_types: list[str]
    tools_used: list[str]
    source_message_ids: list[str]
    search_metadata: SessionTurnSearchMetadata
    has_tool_activity: bool


def _normalize_text(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def _metadata(row: Any) -> dict[str, JSONValue]:
    metadata = getattr(row, "message_metadata", None)
    if not isinstance(metadata, Mapping):
        return {}
    normalized = to_json_compatible({key: value for key, value in metadata.items()})
    return cast(dict[str, JSONValue], normalized) if isinstance(normalized, dict) else {}


def _sender_type(row: Any) -> str:
    normalized = str(getattr(row, "sender_type", "") or "").strip().lower()
    if normalized == "ai":
        return "assistant"
    return normalized


def _row_order(row: Any) -> int:
    value = getattr(row, "message_order", None)
    return int(value) if isinstance(value, int) else 0


def _extract_trace(rows: list[Any]) -> tuple[str | None, str | None, str | None]:
    turn_id = None
    execution_id = None
    trace_key = None
    for row in rows:
        metadata = _metadata(row)
        turn_id = turn_id or _normalize_text(metadata.get("turn_id"))
        execution_id = execution_id or _normalize_text(metadata.get("execution_id"))
        trace_key = trace_key or _normalize_text(metadata.get("trace_key"))
        if turn_id and execution_id and trace_key:
            break
    return turn_id, execution_id, trace_key


def _derive_document_key(*, session_id: UUID, turn_id: str | None, execution_id: str | None, trace_key: str | None, rows: list[Any]) -> str | None:
    cluster_start_id = getattr(rows[0], "message_id", None) if rows else None
    cluster_suffix = f":start:{cluster_start_id}" if cluster_start_id else ""
    if trace_key:
        return f"session:{session_id}:trace:{trace_key}{cluster_suffix}"
    if execution_id and turn_id:
        return f"session:{session_id}:execution:{execution_id}:turn:{turn_id}{cluster_suffix}"
    if execution_id:
        return f"session:{session_id}:execution:{execution_id}{cluster_suffix}"
    if turn_id:
        return f"session:{session_id}:turn:{turn_id}{cluster_suffix}"
    if cluster_start_id:
        return f"session:{session_id}:message:{cluster_start_id}"
    return None


def _extract_tool_names_from_tool_calls(tool_calls: Any) -> list[str]:
    names: list[str] = []
    if isinstance(tool_calls, dict):
        tool_calls = [tool_calls]
    if not isinstance(tool_calls, list):
        return names
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        name = call.get("name")
        if not name and isinstance(call.get("function"), dict):
            name = call["function"].get("name")
        normalized = _normalize_text(name)
        if normalized and normalized not in names:
            names.append(normalized)
    return names


def _content_text(row: Any) -> str:
    content = getattr(row, "content", "") or ""
    try:
        extracted = extract_text(content)
    except Exception:
        extracted = ""
    if extracted:
        return extracted
    if isinstance(content, (dict, list)):
        try:
            return cast(str, safe_json_dumps(content, ensure_ascii=False))
        except Exception:
            return cast(str, safe_json_dumps({"_non_serializable_type": type(content).__name__}, ensure_ascii=False))
    return ""


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return truncate_text_middle(value, max_chars=limit)


def build_session_turn_search_projection(rows: list[Any]) -> SessionTurnSearchProjection | None:
    """Build a local-search read model from projected chat rows.

    Rows must belong to one durable turn/trace. The function is intentionally
    pure and embedding-free so it can be tested without DB/API side effects.
    """
    durable_rows = sorted([row for row in rows if row is not None], key=_row_order)
    if not durable_rows:
        return None

    session_id = getattr(durable_rows[0], "session_id", None)
    user_id = getattr(durable_rows[0], "user_id", None)
    if not isinstance(session_id, UUID) or not isinstance(user_id, UUID):
        return None

    turn_id, execution_id, trace_key = _extract_trace(durable_rows)
    document_key = _derive_document_key(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=execution_id,
        trace_key=trace_key,
        rows=durable_rows,
    )
    if not document_key:
        return None

    body_parts: list[str] = []
    tool_parts: list[str] = []
    sender_types: list[str] = []
    tools_used: list[str] = []
    source_message_ids: list[str] = []
    ai_instance_id = None
    first_message_order = _row_order(durable_rows[0])
    last_message_order = _row_order(durable_rows[-1])
    first_message_id = getattr(durable_rows[0], "message_id", None)
    anchor_message_id = getattr(durable_rows[-1], "message_id", None)
    first_message_timestamp = getattr(durable_rows[0], "timestamp", None)
    last_message_timestamp = getattr(durable_rows[-1], "timestamp", None)
    anchor_message_timestamp = last_message_timestamp

    for row in durable_rows:
        sender_type = _sender_type(row)
        if sender_type and sender_type not in sender_types:
            sender_types.append(sender_type)
        row_message_id = getattr(row, "message_id", None)
        if row_message_id:
            source_message_ids.append(str(row_message_id))
        if ai_instance_id is None:
            candidate_ai = getattr(row, "ai_instance_id", None)
            if isinstance(candidate_ai, UUID):
                ai_instance_id = candidate_ai

        text = _content_text(row).strip()
        tool_names = _extract_tool_names_from_tool_calls(getattr(row, "tool_calls", None))
        for name in tool_names:
            if name not in tools_used:
                tools_used.append(name)

        if sender_type in {"tool", "function"}:
            tool_call_id = _normalize_text(getattr(row, "tool_call_id", None))
            if tool_call_id and tool_call_id not in tools_used:
                tools_used.append(tool_call_id)
            if text:
                label = f"Tool {tool_call_id}" if tool_call_id else "Tool"
                tool_parts.append(f"{label}:\n{text}")
            continue

        if sender_type == "assistant" and tool_names:
            body_parts.append("Assistant tool calls: " + ", ".join(tool_names))
        if text:
            role = "User" if sender_type == "user" else "Assistant" if sender_type == "assistant" else sender_type.title()
            body_parts.append(f"{role}:\n{text}")

    raw_body_text = "\n\n".join(part for part in body_parts if part).strip()
    raw_tool_text = "\n\n".join(part for part in tool_parts if part).strip()
    body_text = _truncate(raw_body_text, _MAX_BODY_CHARS)
    tool_text = _truncate(raw_tool_text, _MAX_TOOL_CHARS)
    search_sections = [section for section in (body_text, tool_text) if section]
    if tools_used:
        search_sections.append("Tools used: " + ", ".join(tools_used))
    raw_search_text = "\n\n".join(search_sections).strip()
    search_text = _truncate(raw_search_text, _MAX_SEARCH_CHARS)
    if not search_text:
        return None

    truncated_fields = []
    if len(raw_body_text) > _MAX_BODY_CHARS:
        truncated_fields.append("body_text")
    if len(raw_tool_text) > _MAX_TOOL_CHARS:
        truncated_fields.append("tool_text")
    if len(raw_search_text) > _MAX_SEARCH_CHARS:
        truncated_fields.append("search_text")

    return SessionTurnSearchProjection(
        document_key=document_key,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        turn_id=turn_id,
        execution_id=execution_id,
        trace_key=trace_key,
        first_message_id=first_message_id if isinstance(first_message_id, UUID) else None,
        anchor_message_id=anchor_message_id if isinstance(anchor_message_id, UUID) else None,
        first_message_order=first_message_order,
        last_message_order=last_message_order,
        first_message_timestamp=first_message_timestamp if isinstance(first_message_timestamp, datetime) else None,
        last_message_timestamp=last_message_timestamp if isinstance(last_message_timestamp, datetime) else None,
        anchor_message_timestamp=anchor_message_timestamp if isinstance(anchor_message_timestamp, datetime) else None,
        search_text=search_text,
        body_text=body_text,
        tool_text=tool_text,
        sender_types=sender_types,
        tools_used=tools_used,
        source_message_ids=source_message_ids,
        search_metadata={
            "source": "canonical_projected_chat_rows",
            "source_version": SOURCE_VERSION,
            "row_count": len(durable_rows),
            "bounded": True,
            "text_complete": not truncated_fields,
            "truncated_fields": truncated_fields,
            "char_limits": {
                "body_text": _MAX_BODY_CHARS,
                "tool_text": _MAX_TOOL_CHARS,
                "search_text": _MAX_SEARCH_CHARS,
            },
        },
        has_tool_activity=bool(tool_parts or tools_used),
    )


def _row_matches_trace_selector(row: Any, selector: dict[str, str]) -> bool:
    if not selector:
        return False
    metadata = _metadata(row)
    for key, expected in selector.items():
        if _normalize_text(metadata.get(key)) != expected:
            return False
    return True


def _build_trace_selector_where_conditions(selector: dict[str, str]) -> list[Any]:
    conditions: list[Any] = []
    for key, expected in selector.items():
        normalized = _normalize_text(expected)
        if normalized:
            conditions.append(ChatMessage.message_metadata[key].as_string() == normalized)
    return conditions


async def _get_preceding_user_boundary_row(
    db: AsyncSession,
    *,
    session_id: UUID,
    before_message_order: int | None,
) -> ChatMessage | None:
    if before_message_order is None:
        return None
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.message_order < before_message_order,
        )
        .order_by(ChatMessage.message_order.desc())
        .limit(1)
    )
    result = await db.execute(stmt)
    scalar_result = result.scalars()
    rows = list(scalar_result.all())
    if not rows:
        return None
    candidate = rows[0]
    return candidate if _sender_type(candidate) == "user" else None


async def list_projected_turn_rows_by_trace(
    db: AsyncSession,
    *,
    session_id: UUID,
    selector: dict[str, str],
    include_preceding_user_boundary: bool = True,
) -> list[ChatMessage]:
    """Return projected rows for one durable execution/turn trace.

    If the durable assistant/tool rows are immediately preceded by a user row
    that lacks trace metadata, include that user boundary in the derived search
    document without making it a second history owner.
    """
    if not selector:
        return []
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            *_build_trace_selector_where_conditions(selector),
        )
        .order_by(ChatMessage.message_order)
    )
    result = await db.execute(stmt)
    rows = [row for row in result.scalars().all() if _row_matches_trace_selector(row, selector)]
    if not rows or not include_preceding_user_boundary:
        return rows
    first_order = getattr(rows[0], "message_order", None)
    if not isinstance(first_order, int):
        return rows
    preceding_user = await _get_preceding_user_boundary_row(
        db,
        session_id=session_id,
        before_message_order=first_order,
    )
    if preceding_user is None:
        return rows
    return [preceding_user, *rows]


def apply_session_turn_search_projection_to_document(
    document: SessionTurnSearchDocument,
    projection: SessionTurnSearchProjection,
) -> None:
    """Apply projection fields while preserving the document identity/key.

    Search documents are derived read models. Maintenance repairs may need to
    refresh multiple historical keys for the same durable turn without creating
    another document owner or changing their stable document IDs.
    """
    values = {
        "session_id": projection.session_id,
        "ai_instance_id": projection.ai_instance_id,
        "turn_id": projection.turn_id,
        "execution_id": projection.execution_id,
        "trace_key": projection.trace_key,
        "first_message_id": projection.first_message_id,
        "anchor_message_id": projection.anchor_message_id,
        "first_message_order": projection.first_message_order,
        "last_message_order": projection.last_message_order,
        "first_message_timestamp": projection.first_message_timestamp,
        "last_message_timestamp": projection.last_message_timestamp,
        "anchor_message_timestamp": projection.anchor_message_timestamp,
        "search_text": projection.search_text,
        "body_text": projection.body_text,
        "tool_text": projection.tool_text,
        "sender_types": clone_json_value(projection.sender_types),
        "tools_used": clone_json_value(projection.tools_used),
        "source_message_ids": clone_json_value(projection.source_message_ids),
        "search_metadata": clone_json_value(projection.search_metadata),
        "has_tool_activity": projection.has_tool_activity,
        "source_version": SOURCE_VERSION,
    }
    for key, value in values.items():
        setattr(document, key, value)


async def upsert_session_turn_search_projection(
    db: AsyncSession,
    *,
    rows: list[Any],
) -> SessionTurnSearchProjection | None:
    """Upsert a derived local-search document for one projected turn.

    This function does not commit. Callers own the transaction boundary.
    """
    projection = build_session_turn_search_projection(rows)
    if projection is None:
        return None

    result = await db.execute(
        select(SessionTurnSearchDocument).where(
            SessionTurnSearchDocument.user_id == projection.user_id,
            SessionTurnSearchDocument.document_key == projection.document_key,
        )
    )
    existing = result.scalar_one_or_none()
    if existing is None:
        existing = SessionTurnSearchDocument(
            document_key=projection.document_key,
            user_id=projection.user_id,
        )
        db.add(existing)
    apply_session_turn_search_projection_to_document(existing, projection)
    await db.flush()
    return projection


async def upsert_session_turn_search_projection_for_trace(
    db: AsyncSession,
    *,
    session_id: UUID,
    selector: dict[str, str],
) -> SessionTurnSearchProjection | None:
    """Refresh the derived local-search document for a durable turn trace."""
    rows = await list_projected_turn_rows_by_trace(db, session_id=session_id, selector=selector)
    return await upsert_session_turn_search_projection(db, rows=rows)


def _trace_selector_for_row(row: Any) -> dict[str, str]:
    metadata = _metadata(row)
    selector: dict[str, str] = {}
    for key in ("trace_key", "turn_id", "execution_id"):
        normalized = _normalize_text(metadata.get(key))
        if normalized:
            selector[key] = normalized
    return selector


async def _following_turn_output_selector(
    db: AsyncSession,
    *,
    message: Any,
    session_id: UUID,
) -> dict[str, str]:
    if _sender_type(message) != "user":
        return {}
    message_order = getattr(message, "message_order", None)
    if not isinstance(message_order, int):
        return {}

    result = await db.execute(
        select(ChatMessage)
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.message_order > message_order,
        )
        .order_by(ChatMessage.message_order)
        .limit(1)
    )
    rows = list(result.scalars().all())
    if not rows or _sender_type(rows[0]) not in {"assistant", "tool", "function"}:
        return {}
    return _trace_selector_for_row(rows[0])


async def refresh_session_turn_search_projection_for_message(
    db: AsyncSession,
    *,
    message: Any,
) -> SessionTurnSearchProjection | None:
    """Replace every derived search document carrying one edited message.

    User boundary rows commonly have no trace metadata, so their owning turn is
    recovered from the immediately following assistant/tool row. The old document
    is deleted before rebuilding; this also removes stale text when an edit makes
    the resulting projection empty. Missing projection tables are tolerated because
    such a deployment cannot retain a stale derived document.
    """
    session_id = getattr(message, "session_id", None)
    if not isinstance(session_id, UUID):
        return None

    selector = _trace_selector_for_row(message)
    if not selector:
        selector = await _following_turn_output_selector(
            db,
            message=message,
            session_id=session_id,
        )

    refs = capture_session_turn_search_row_refs([message])
    await delete_session_turn_search_projection_for_rows(
        db,
        session_id=session_id,
        refs=refs,
    )

    async def _rebuild() -> SessionTurnSearchProjection | None:
        if selector:
            return await upsert_session_turn_search_projection_for_trace(
                db,
                session_id=session_id,
                selector=selector,
            )
        return await upsert_session_turn_search_projection(db, rows=[message])

    begin_nested = getattr(db, "begin_nested", None)
    try:
        if callable(begin_nested):
            async with begin_nested():
                return await _rebuild()
        return await _rebuild()
    except Exception as exc:
        if is_missing_session_turn_search_documents_error(exc):
            logger.warning(
                "[SessionTurnSearchProjection] Skipped message refresh: projection table unavailable (%s)",
                exc,
            )
            return None
        raise


@dataclass(slots=True, frozen=True)
class SessionTurnSearchRowRef:
    """Identity of one durable chat row, captured before that row is deleted.

    Deletion callers must snapshot these values *before* removing the chat rows:
    once the ORM instances are deleted the trace metadata is no longer reliably
    readable, and without it the derived documents cannot be located.
    """

    message_id: UUID | None
    message_order: int | None
    trace_key: str | None
    execution_id: str | None
    turn_id: str | None


def capture_session_turn_search_row_refs(rows: list[Any]) -> list[SessionTurnSearchRowRef]:
    """Snapshot the identity of rows that are about to be deleted."""
    refs: list[SessionTurnSearchRowRef] = []
    for row in rows:
        if row is None:
            continue
        metadata = _metadata(row)
        message_id = getattr(row, "message_id", None)
        message_order = getattr(row, "message_order", None)
        refs.append(
            SessionTurnSearchRowRef(
                message_id=message_id if isinstance(message_id, UUID) else None,
                message_order=message_order if isinstance(message_order, int) else None,
                trace_key=_normalize_text(metadata.get("trace_key")),
                execution_id=_normalize_text(metadata.get("execution_id")),
                turn_id=_normalize_text(metadata.get("turn_id")),
            )
        )
    return refs


def is_missing_session_turn_search_documents_error(exc: Exception) -> bool:
    """Return True when this database has no session-turn-search projection table.

    A deployment that has not applied the projection migrations must still be able
    to delete conversation history, and an absent table means there is no derived
    residue to remove. This is the only failure the delete path tolerates: every
    other error must surface, because silently swallowing it would leave verbatim
    conversation text searchable after the owner asked for it to be deleted.
    """
    for candidate in (exc, getattr(exc, "orig", None), getattr(exc, "__cause__", None)):
        if candidate is None:
            continue
        sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if sqlstate in {"42P01", "42703"}:
            return True
    message = str(exc).lower()
    return "session_turn_search_documents" in message and (
        "does not exist" in message
        or "no such table" in message
        or "no such column" in message
        or "undefinedtable" in message
        or "undefined table" in message
        or "undefinedcolumn" in message
    )


def _deleted_rowcount(result: Any) -> int:
    # Reported for receipts only; never used to decide whether the delete happened.
    # Some drivers report -1 for statements they cannot count.
    rowcount = getattr(result, "rowcount", None)
    if not isinstance(rowcount, int) or rowcount < 0:
        return 0
    return rowcount


async def _execute_projection_delete(db: AsyncSession, stmt: Any, *, context: str) -> int:
    begin_nested = getattr(db, "begin_nested", None)
    if not callable(begin_nested):
        result = await db.execute(stmt)
        await db.flush()
        return _deleted_rowcount(result)

    # Derived-projection SQL can abort a PostgreSQL transaction. Isolating the
    # statement in a savepoint keeps the caller's owning transaction — which also
    # carries the chat_messages deletion — usable when the table is absent.
    try:
        async with begin_nested():
            result = await db.execute(stmt)
            await db.flush()
    except Exception as exc:
        if is_missing_session_turn_search_documents_error(exc):
            logger.warning(
                "[SessionTurnSearchProjection] Skipped %s delete: projection table unavailable (%s)",
                context,
                exc,
            )
            return 0
        raise
    return _deleted_rowcount(result)


async def delete_session_turn_search_projection_for_session(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID | None = None,
) -> int:
    """Delete every derived search document for one session.

    This function does not commit. Callers own the transaction boundary so the
    projection delete lands with the chat-row delete it belongs to.
    """
    if not isinstance(session_id, UUID):
        return 0
    conditions = [SessionTurnSearchDocument.session_id == session_id]
    if isinstance(user_id, UUID):
        conditions.append(SessionTurnSearchDocument.user_id == user_id)
    return await _execute_projection_delete(
        db,
        delete(SessionTurnSearchDocument).where(*conditions),
        context="session",
    )


def _trace_identity_condition(ref: SessionTurnSearchRowRef) -> Any | None:
    # Mirrors _derive_document_key precedence so a ref resolves to the same
    # documents the projection writer would have produced for that row.
    if ref.trace_key:
        return SessionTurnSearchDocument.trace_key == ref.trace_key
    if ref.execution_id and ref.turn_id:
        return and_(
            SessionTurnSearchDocument.execution_id == ref.execution_id,
            SessionTurnSearchDocument.turn_id == ref.turn_id,
        )
    if ref.execution_id:
        return SessionTurnSearchDocument.execution_id == ref.execution_id
    if ref.turn_id:
        return SessionTurnSearchDocument.turn_id == ref.turn_id
    return None


async def delete_session_turn_search_projection_for_rows(
    db: AsyncSession,
    *,
    session_id: UUID,
    refs: list[SessionTurnSearchRowRef],
) -> int:
    """Delete derived search documents that carry text from the given deleted rows.

    A document is removed when it overlaps a deleted row by message-order span, by
    cluster anchor id, or by turn/execution trace identity. Documents cluster several
    rows, so removing one row of a turn drops the whole turn's document rather than
    leaving that row's verbatim text embedded in it. Over-deleting a derived read
    model is recoverable (SessionTurnSearchBackfillService rebuilds it from the
    surviving chat rows); under-deleting leaves deleted conversation text searchable.

    This function does not commit. Callers own the transaction boundary.
    """
    if not isinstance(session_id, UUID) or not refs:
        return 0

    match_conditions: list[Any] = []

    message_ids = [ref.message_id for ref in refs if ref.message_id is not None]
    if message_ids:
        match_conditions.append(SessionTurnSearchDocument.first_message_id.in_(message_ids))
        match_conditions.append(SessionTurnSearchDocument.anchor_message_id.in_(message_ids))

    orders = [ref.message_order for ref in refs if ref.message_order is not None]
    if orders:
        # A document's text is built from rows whose message_order lies within
        # [first_message_order, last_message_order]; any overlap with the deleted
        # range means the document carries text from at least one deleted row.
        match_conditions.append(
            and_(
                SessionTurnSearchDocument.first_message_order <= max(orders),
                SessionTurnSearchDocument.last_message_order >= min(orders),
            )
        )

    # Trace identity catches documents written before the order columns were
    # populated, where a middle row of the cluster would otherwise be missed.
    seen_traces: set[tuple[str | None, str | None, str | None]] = set()
    for ref in refs:
        trace_identity = (ref.trace_key, ref.execution_id, ref.turn_id)
        if trace_identity in seen_traces:
            continue
        seen_traces.add(trace_identity)
        condition = _trace_identity_condition(ref)
        if condition is not None:
            match_conditions.append(condition)

    if not match_conditions:
        return 0

    return await _execute_projection_delete(
        db,
        delete(SessionTurnSearchDocument).where(
            SessionTurnSearchDocument.session_id == session_id,
            or_(*match_conditions),
        ),
        context="rows",
    )


__all__ = [
    "SessionTurnSearchMetadata",
    "SessionTurnSearchProjection",
    "SessionTurnSearchRowRef",
    "SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS",
    "apply_session_turn_search_projection_to_document",
    "build_session_turn_search_projection",
    "capture_session_turn_search_row_refs",
    "delete_session_turn_search_projection_for_rows",
    "delete_session_turn_search_projection_for_session",
    "is_missing_session_turn_search_documents_error",
    "list_projected_turn_rows_by_trace",
    "refresh_session_turn_search_projection_for_message",
    "upsert_session_turn_search_projection",
    "upsert_session_turn_search_projection_for_trace",
]
