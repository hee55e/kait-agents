"""Recognize an interrupted UI replay of an already projected recursion flush."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    is_synthetic_meta_separator_row,
    project_durable_turn_rows,
    require_verified_projection_coverage,
)
from kait_os_main.core.common.tool_content_authority import tool_row_has_model_projection_content_authority
from kait_os_main.core.common.tool_turn_repair import tool_call_semantic_signature
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal


def _already_projected(data: dict[str, Any], durable: list[dict[str, Any]]) -> bool:
    """A UI snapshot groups many calls under one preamble; never merge it by row count.

    Require identical text, ordered distinct calls with exact arguments and an
    authoritative result for each. Provider-native searches are rendered as
    synthetic tool pairs in the UI, but live inside provider content on disk.
    """
    incoming = data.get("canonical_turn_transcript")
    if not isinstance(incoming, list) or not incoming or any(
        not isinstance(r, dict) or r.get("role") not in ("assistant", "tool") for r in incoming
    ):
        return False
    parts = [p for r in incoming if r.get("role") == "assistant" for p in r.get("content") or []]
    if data.get("content") != parts or any(
        not isinstance(p, dict) or p.get("type") not in ("text", "tool_use") for p in parts
    ):
        return False
    calls = [tool_call_semantic_signature(p) for p in parts if p["type"] == "tool_use"]
    if not calls or None in calls or calls != [
        tool_call_semantic_signature(c) for r in incoming for c in r.get("tool_calls") or []
    ]:
        return False
    ids = [c[0] for c in calls if c is not None]
    results = [r for r in incoming if r.get("role") == "tool"]
    if len(ids) != len(set(ids)) or ids != [r.get("tool_call_id") for r in results]:
        return False
    if any(tool_row_has_model_projection_content_authority(r) for r in results):
        return False  # never discard a model-facing revision
    saved = [p for r in durable if r.get("role") == "assistant" for p in r.get("content") or []]
    native = {p.get("id") for p in saved if p.get("type") == "web_search_call" and p.get("status") == "completed"}
    owned = [r.get("tool_call_id") for r in durable if tool_row_has_model_projection_content_authority(r)]
    required = set(ids) - native
    if not required or [i for i in owned if i in required] != [i for i in ids if i in required]:
        return False
    for part in parts:
        if part["type"] == "text":
            if set(part) != {"text", "type"} or not isinstance(part["text"], str):
                return False
        elif part.get("id") in native:
            args = part.get("input")
            if part.get("name") != "web_search" or not isinstance(args, dict) or args.get("item_id") != part["id"]:
                return False

    def visible(sequence):
        for part in sequence:
            if part.get("type") == "text":
                # Provider rows also retain message ID, status and phase.
                yield ("text", part.get("text"))
            elif part.get("type") == "tool_use" and part.get("id") in required:
                yield tool_call_semantic_signature(part)

    return list(visible(parts)) == list(visible(saved))


async def covered_interrupt_flush(db: AsyncSession, row: ExecutionEventJournal) -> dict[str, Any] | None:
    """Return a still-live receipt, never a historical guess across a new boundary."""
    data = row.payload.get("data") or {}
    meta = data.get("metadata") or {}
    boundary = data.get("assistant_boundary_id")
    if (data.get("message_id") or not row.turn_id or not row.session_id or not boundary
            or meta.get("assistant_boundary_id") != boundary or meta.get("interrupted") is not True
            or meta.get("execution_id") != str(row.execution_id) or meta.get("turn_id") != row.turn_id):
        return None
    event = ExecutionEventJournal
    prior = await db.scalar(select(event).where(
        event.execution_id == row.execution_id, event.seq < row.seq,
        event.event_type.in_(("assistant_stream_progress", "partial_content", "compaction_fact")),
    ).order_by(event.seq.desc()).limit(1))
    if (prior is None or prior.source != "recursion_input_injection_flush" or prior.turn_id != row.turn_id
            or prior.session_id != row.session_id or prior.user_id != row.user_id or prior.ai_instance_id != row.ai_instance_id):
        return None
    previous = prior.payload["data"]
    receipt = previous.get("projection_coverage_receipt")
    if previous.get("assistant_boundary_id") != boundary or not receipt:
        return None
    try:
        require_verified_projection_coverage(receipt, require_persisted_rows=True)
    except ValueError:
        return None
    head = receipt["persisted_rows"][0]
    durable = receipt.get("canonical_turn_transcript")
    if not durable or head["message_id"] != previous.get("message_id") or not _already_projected(data, durable):
        return None
    # Recheck the physical tail, including inline separators, under the writer's
    # sequence lock. A deleted row, a real steering input or a newer answer
    # invalidates the receipt even if the former body is an exact match.
    live = await db.scalars(select(ChatMessage).where(
        ChatMessage.session_id == row.session_id, ChatMessage.message_order >= head["message_order"],
    ).order_by(ChatMessage.message_order).limit(row.seq + len(durable) + 1))
    block = []
    for index, item in enumerate(live):
        if index >= row.seq + len(durable):
            return None  # truncated reads cannot prove tail ownership
        metadata = item.message_metadata or {}
        if (metadata.get("execution_id") != str(row.execution_id) or metadata.get("turn_id") != row.turn_id
                or item.user_id != row.user_id or item.ai_instance_id != row.ai_instance_id):
            return None
        if (item.sender_type == "user" and is_synthetic_meta_separator_row(item)
                and not metadata.get("durable_owner_input_boundary") and not metadata.get("durable_actor_input_boundary")):
            continue
        if item.sender_type not in ("assistant", "tool"):
            return None
        block.append(item)
    if not block or str(block[0].message_id) != head["message_id"] or project_durable_turn_rows(block) != durable:
        return None
    return receipt
