"""Verified projection-receipt handling for same-turn compaction adoption."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    canonical_turn_row_covers_source_identity,
    require_verified_projection_coverage,
)
from kait_os_main.core.common.session_compaction_runtime import (
    committed_span_boundaries,
    ends_retained_projection,
    extract_history_order_from_prompt_message,
    is_compaction_summary_prompt_message,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value

ProjectionRow = dict[str, object]
ProjectionReceipt = dict[str, object]


def derive_orderless_compaction_source_identity(
    *,
    provisional_cutoff: int,
    summarized_source_messages: list[Message] | tuple[Message, ...] | None,
    derive_transcript: Callable[..., object],
) -> tuple[int, list[ProjectionRow], bool]:
    source_messages = [
        message
        for message in list(summarized_source_messages or ())
        if isinstance(message, Message)
    ]
    if not source_messages:
        return provisional_cutoff, [], False

    from kait_os_main.core.execution.response_processor import ResponseProcessor

    interiors, span_ends = committed_span_boundaries(source_messages, strict=True)
    last_explicit_order = provisional_cutoff
    orderless_tail: list[Message] = []
    for source_message in source_messages:
        if id(source_message) in interiors:
            continue
        if id(source_message) in span_ends:
            # Only this exact block has been proved; never discard an earlier
            # unresolved assistant just because a later block has a cutoff.
            last_explicit_order = max(last_explicit_order, span_ends[id(source_message)])
            continue
        source_order = extract_history_order_from_prompt_message(source_message)
        if isinstance(source_order, int):
            last_explicit_order = max(last_explicit_order, source_order)
            orderless_tail.clear()
            continue
        if span_ends and (
            is_compaction_summary_prompt_message(source_message)
            or ResponseProcessor._is_runtime_internal_message(source_message)
            or source_message.role == "system"
            or ResponseProcessor._is_skill_input_injection_model_context_message(source_message)
        ):
            continue
        orderless_tail.append(source_message)
    if not orderless_tail:
        return last_explicit_order, [], False

    expected_transcript_rows: list[ProjectionRow] = []
    pending_rows: list[ProjectionRow] = []

    def flush_input_bounded_rows() -> None:
        # Per-assistant derivation can leave a plain suffix after a multi-call
        # batch. The persistence producer folds that suffix into the next call
        # owner. Use its exact grouping, not an invented persisted occurrence.
        expected_transcript_rows.extend(
            ResponseProcessor.group_canonical_assistant_prefix_rows(pending_rows)
        )
        pending_rows.clear()

    for source_message in orderless_tail:
        if ResponseProcessor._is_runtime_internal_message(source_message):
            continue
        role = str(getattr(source_message, "role", "") or "").strip().lower()
        if role == "user" and (
            ResponseProcessor._is_durable_owner_input_boundary_message(source_message)
            or ResponseProcessor._is_durable_actor_input_boundary_message(source_message)
        ):
            flush_input_bounded_rows()
            continue
        if role != "assistant":
            continue
        expected_transcript = derive_transcript(
            source_message,
            source_messages=orderless_tail,
        )
        if expected_transcript:
            pending_rows.extend(cast(list[ProjectionRow], expected_transcript))
        if ends_retained_projection(source_message):
            # The next response was produced from a fresh initial_msg_count.
            # Keep every row to prove, but never fold across that reset.
            flush_input_bounded_rows()
    flush_input_bounded_rows()
    return last_explicit_order, expected_transcript_rows, True


async def load_prior_verified_compaction_projection_receipts(
    *,
    db_session: AsyncSession | None,
    execution_id: object,
    turn_id: object | None,
    expected_transcript_rows: list[ProjectionRow],
) -> list[ProjectionReceipt]:
    """Recover committed projection proof for an already-flushed summarized prefix."""

    normalized_execution_id = str(execution_id or "").strip()
    if db_session is None or not normalized_execution_id or not expected_transcript_rows:
        return []

    stmt = (
        select(ExecutionEventJournal)
        .where(
            ExecutionEventJournal.execution_id == normalized_execution_id,
            # Steering can durably project the in-flight assistant text after the
            # completed occurrence flush. Both facts own verified persisted rows;
            # ignoring partial_content leaves a hole in the summarized live tail.
            ExecutionEventJournal.event_type.in_(
                ("assistant_stream_progress", "partial_content")
            ),
        )
        .order_by(
            ExecutionEventJournal.seq.asc(),
            ExecutionEventJournal.created_at.asc(),
        )
    )
    normalized_turn_id = str(turn_id or "").strip()
    if normalized_turn_id:
        stmt = stmt.where(ExecutionEventJournal.turn_id == normalized_turn_id)
    rows = list((await db_session.execute(stmt)).scalars().all())

    recovered: list[ProjectionReceipt] = []
    seen_persisted_sequences: set[tuple[tuple[str, int], ...]] = set()
    for row in rows:
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        candidates: list[ProjectionReceipt] = []
        raw_packet = data.get("projection_coverage_receipts")
        if isinstance(raw_packet, list):
            candidates.extend(
                receipt for receipt in raw_packet if isinstance(receipt, dict)
            )
        final_receipt = data.get("projection_coverage_receipt")
        if isinstance(final_receipt, dict):
            candidates.append(final_receipt)

        for receipt in candidates:
            try:
                require_verified_projection_coverage(
                    receipt,
                    require_persisted_rows=True,
                )
            except ValueError:
                continue
            canonical_rows = receipt.get("canonical_turn_transcript")
            persisted_rows = receipt.get("persisted_rows")
            incoming_count = receipt.get("incoming_row_count")
            if (
                not isinstance(canonical_rows, list)
                or not isinstance(persisted_rows, list)
                or len(canonical_rows) != len(persisted_rows)
                or not isinstance(incoming_count, int)
                or isinstance(incoming_count, bool)
                or incoming_count <= 0
                or incoming_count > len(canonical_rows)
            ):
                continue
            incoming_rows = canonical_rows[-incoming_count:]
            if not any(
                canonical_turn_row_covers_source_identity(expected_row, candidate_row)
                for expected_row in expected_transcript_rows
                for candidate_row in incoming_rows
            ):
                continue
            persisted_sequence = tuple(
                (
                    str(persisted_row.get("message_id") or "").strip(),
                    int(persisted_row.get("message_order")),
                )
                for persisted_row in persisted_rows
            )
            if persisted_sequence in seen_persisted_sequences:
                continue
            seen_persisted_sequences.add(persisted_sequence)
            recovered.append(cast(ProjectionReceipt, clone_json_value(receipt)))
    return recovered


def resolve_verified_compaction_cutoff(
    *,
    provisional_cutoff: int,
    last_explicit_order: int,
    expected_transcript_rows: list[ProjectionRow],
    has_orderless_tail: bool,
    projection_coverage_receipts: list[ProjectionReceipt],
) -> int:
    if not has_orderless_tail:
        return last_explicit_order
    if not expected_transcript_rows:
        raise ValueError("Orderless summarized tail has no canonical persistence identity")

    # Journal arrival order is not durable row order. A later event can re-emit an
    # earlier range (partial_content / steering projection), and a terminal
    # projection can commit a range whose progress event was flushed after a
    # different range began. Matching in arrival order let one misplaced receipt
    # stall the expected cursor permanently, so identical verified rows produced
    # different cutoffs depending on which event happened to be written first.
    # Order the verified rows by their durable position before matching.
    ordered_rows: list[tuple[int, ProjectionRow]] = []
    for receipt in projection_coverage_receipts:
        require_verified_projection_coverage(receipt, require_persisted_rows=True)
        canonical_rows = receipt.get("canonical_turn_transcript")
        persisted_rows = receipt.get("persisted_rows")
        if not isinstance(canonical_rows, list) or not isinstance(persisted_rows, list):
            raise ValueError("Canonical persistence receipt is missing ordered row identity")
        if len(canonical_rows) != len(persisted_rows):
            raise ValueError("Canonical persistence receipt row identity is misaligned")
        incoming_count = receipt.get("incoming_row_count")
        if (
            not isinstance(incoming_count, int)
            or isinstance(incoming_count, bool)
            or incoming_count <= 0
            or incoming_count > len(persisted_rows)
        ):
            raise ValueError("Canonical persistence receipt has invalid incoming row coverage")
        incoming_rows = canonical_rows[-incoming_count:]
        incoming_persisted_rows = persisted_rows[-incoming_count:]
        for canonical_row, persisted_row in zip(
            incoming_rows,
            incoming_persisted_rows,
            strict=True,
        ):
            message_order = persisted_row.get("message_order")
            if not isinstance(message_order, int) or isinstance(message_order, bool):
                raise ValueError("Canonical persistence receipt has invalid message_order")
            ordered_rows.append((message_order, canonical_row))

    # Stable sort: equal message_order keeps receipt arrival order.
    ordered_rows.sort(key=lambda item: item[0])

    matched_orders: list[int] = []
    expected_cursor = 0
    for message_order, canonical_row in ordered_rows:
        if expected_cursor >= len(expected_transcript_rows):
            break
        if not canonical_turn_row_covers_source_identity(
            expected_transcript_rows[expected_cursor],
            canonical_row,
        ):
            continue
        matched_orders.append(message_order)
        expected_cursor += 1
    if expected_cursor != len(expected_transcript_rows) or not matched_orders:
        error = ValueError("Summarized live tail did not map completely to verified persisted rows")
        # Keep the failure class/message stable, but make the first divergent
        # identity inspectable without logging assistant text, calls, or results.
        unmatched = expected_transcript_rows[expected_cursor]
        metadata = unmatched.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        group = metadata.get("recursion_occurrence_group")
        group_digest = sha256(group.encode("utf-8")).hexdigest()[:16] if isinstance(group, str) else "missing"
        index = metadata.get("recursion_occurrence_index")
        index = index if type(index) is int and index >= 0 else "missing"
        role = unmatched.get("role")
        role = role if role in ("assistant", "tool", "user", "system") else "other"
        error.add_note(
            "compaction_cutoff_identity: "
            f"expected_row_count={len(expected_transcript_rows)} matched_row_count={expected_cursor} "
            f"receipt_count={len(projection_coverage_receipts)} first_unmatched_role={role} "
            f"first_unmatched_occurrence_index={index} first_unmatched_group_sha256={group_digest} "
            f"synthetic_source_repair={bool(metadata.get('pre_compaction_unresolved_tool_turn_repaired'))}"
        )
        raise error
    return max(provisional_cutoff, last_explicit_order, matched_orders[-1])


__all__ = [
    "ProjectionReceipt",
    "ProjectionRow",
    "derive_orderless_compaction_source_identity",
    "load_prior_verified_compaction_projection_receipts",
    "resolve_verified_compaction_cutoff",
]
