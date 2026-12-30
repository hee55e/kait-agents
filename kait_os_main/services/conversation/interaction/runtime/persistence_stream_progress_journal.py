from __future__ import annotations

import logging
import time
from hashlib import sha256
from typing import Any
from uuid import UUID

from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    require_verified_projection_coverage,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

logger = logging.getLogger(__name__)



def _normalize_trace_text(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(getattr(value, "value", value)).strip()
    return normalized or None


def _build_idempotency_key(*, source: str, turn_id: str | None, message_id: Any, content_payload: Any, metadata_payload: dict[str, Any], canonical_turn_transcript: list[dict[str, Any]] | None, processing_time_ms: int | None) -> str:
    fingerprint = sha256(safe_json_dumps({
        "content": content_payload, "metadata": metadata_payload,
        "canonical_turn_transcript": canonical_turn_transcript if canonical_turn_transcript else None,
        "processing_time_ms": processing_time_ms,
    }, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()[:16]
    return ":".join([source, "assistant_stream_progress", turn_id or "no-turn", _normalize_trace_text(message_id) or "draft", fingerprint])


def _extract_projection_admission_receipt(row: Any) -> dict[str, Any] | None:
    """Report why the ledger accepted an event but refused to project it.

    The writer records a ``skipped`` admission receipt on the row instead of
    raising, so the only signal reaching this layer was ``projected_message_id
    is None`` — indistinguishable from a transient failure. Callers need the
    reason to tell "retry later" apart from "another execution owns the session
    tail now", which no retry can undo.
    """
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    receipt = data.get("projection_admission_receipt")
    return clone_json_value(receipt) if isinstance(receipt, dict) else None


def _extract_verified_projection_coverage_receipts(row: Any) -> list[dict[str, Any]]:
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    raw_receipts, raw_final = data.get("projection_coverage_receipts"), data.get("projection_coverage_receipt")
    candidates = raw_receipts if isinstance(raw_receipts, list) else ([raw_final] if isinstance(raw_final, dict) else [])
    if not candidates:
        return []
    if isinstance(raw_final, dict) and raw_final != candidates[-1]:
        logger.warning("[StreamProgressPersistence] Projection receipt packet final/list mismatch")
        return []
    try:
        for receipt in candidates:
            require_verified_projection_coverage(receipt, require_persisted_rows=True)
    except ValueError as exc:
        logger.warning("[StreamProgressPersistence] Ignoring unverified projection receipt packet: %s", exc)
        return []
    return [clone_json_value(receipt) for receipt in candidates]


async def append_assistant_stream_progress_checkpoint(
    *, append_execution_event_fn, db, session_id: UUID, ai_instance_id: Any, user_id: Any,
    message_id: Any, content_payload: Any, metadata_payload: dict[str, Any],
    canonical_turn_transcript: list[dict[str, Any]] | None, processing_time_ms: int | None,
    source: str, projection_coverage_receipts: list[dict[str, Any]] | None = None,
    phases_ms: dict[str, float] | None = None,
    projection_admission: dict[str, Any] | None = None,
) -> Any:
    """Append one durable stream-progress checkpoint event.

    ``phases_ms`` is an optional out-parameter for the caller's latency probe.
    Outer instrumentation showed this single call holding 80-97% of a checkpoint,
    so the sub-steps are timed individually: the payload clone, the whole-payload
    idempotency fingerprint, the journal append (which also drives incremental
    projection), and the receipt extraction. Timing is only recorded when the
    caller asks for it, so the uninstrumented path pays nothing but perf_counter.
    """

    execution_id = _normalize_trace_text(metadata_payload.get("execution_id"))
    if not execution_id:
        # Silent until now: without an execution_id there is no journal to append
        # to, so the checkpoint — including a turn's final content — is dropped
        # with nothing to grep for afterwards.
        logger.warning(
            "[StreamProgressPersistence] checkpoint_skipped gate=no_execution_id source=%s session_id=%s turn_id=%s",
            source,
            session_id,
            _normalize_trace_text(metadata_payload.get("turn_id")),
        )
        return None
    turn_id = _normalize_trace_text(metadata_payload.get("turn_id"))

    record = phases_ms if isinstance(phases_ms, dict) else None

    started = time.perf_counter()
    event_data = {
        "message_id": _normalize_trace_text(message_id),
        "content": clone_json_value(content_payload),
        "metadata": clone_json_value(metadata_payload),
        "canonical_turn_transcript": clone_json_value(canonical_turn_transcript) if canonical_turn_transcript else None,
        "processing_time_ms": processing_time_ms,
    }
    if record is not None:
        record["append_payload_clone"] = (time.perf_counter() - started) * 1000.0

    started = time.perf_counter()
    idempotency_key = _build_idempotency_key(
        source=source, turn_id=turn_id, message_id=message_id,
        content_payload=content_payload, metadata_payload=metadata_payload,
        canonical_turn_transcript=canonical_turn_transcript, processing_time_ms=processing_time_ms,
    )
    if record is not None:
        record["append_idempotency_key"] = (time.perf_counter() - started) * 1000.0

    started = time.perf_counter()
    append_kwargs = {
        "execution_id": execution_id,
        "event_type": "assistant_stream_progress",
        "source": source,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "user_id": user_id,
        "turn_id": turn_id,
        "data": event_data,
        "idempotency_key": idempotency_key,
    }
    row = await append_execution_event_fn(db, **append_kwargs)
    if record is not None:
        record["append_journal_event"] = (time.perf_counter() - started) * 1000.0

    started = time.perf_counter()
    if projection_admission is not None:
        admission_receipt = _extract_projection_admission_receipt(row)
        if admission_receipt:
            projection_admission.update(admission_receipt)
    verified_receipts = _extract_verified_projection_coverage_receipts(row)
    if projection_coverage_receipts is not None:
        projection_coverage_receipts.extend(verified_receipts)
    if record is not None:
        record["append_extract_receipts"] = (time.perf_counter() - started) * 1000.0

    return getattr(row, "projected_message_id", None)
