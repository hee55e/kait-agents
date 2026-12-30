from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    require_verified_projection_coverage,
)
from kait_os_main.core.runtime.service_ports import normalize_canonical_turn_transcript
from kait_os_main.services.conversation.flow import resolve_assistant_content_from_canonical_turn_transcript
from kait_os_main.services.execution.recovery_contracts import RecoveredExecutionEventEnvelope
from kait_os_main.utils.json_utils import clone_json_value

CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE = "canonical_turn_duplicate_recovery"
CANONICAL_TURN_PROJECTION_RECONCILIATION_STATUS = "committed_reconciled"


def _normalize_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def build_canonical_turn_projection_reconciliation_idempotency_key(
    *,
    execution_id: Any,
    turn_id: Any,
    incident_id: Any,
) -> str:
    normalized_execution_id = _normalize_text(execution_id)
    normalized_turn_id = _normalize_text(turn_id)
    normalized_incident_id = _normalize_text(incident_id)
    if not normalized_execution_id or not normalized_turn_id or not normalized_incident_id:
        raise ValueError(
            "canonical turn projection reconciliation idempotency requires execution_id, turn_id, and incident_id"
        )
    return (
        "maintenance:canonical_turn_projection_reconciled:"
        f"{normalized_execution_id}:{normalized_turn_id}:{normalized_incident_id}"
    )


@dataclass(frozen=True, slots=True)
class VerifiedCanonicalTurnProjectionReconciliation:
    canonical_turn_transcript: list[dict[str, Any]]
    content: Any
    persisted_rows: list[dict[str, Any]]
    execution_status: str
    response_projection_status: str
    supersedes_seq: int
    prior_journal_seq: int
    incident_id: str
    message_id: str


def verify_canonical_turn_projection_reconciliation(
    envelope: RecoveredExecutionEventEnvelope,
    *,
    expected_execution_id: str,
    expected_turn_id: str | None,
    expected_session_id: str | None,
    current_execution_status: str | None,
) -> VerifiedCanonicalTurnProjectionReconciliation | None:
    from kait_os_main.core.execution.semantic_durable_ledger import (
        JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
        SEMANTIC_DURABLE_LEDGER_OWNER,
    )

    if envelope.event_type != JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED:
        return None
    if (
        not _normalize_text(expected_turn_id)
        or not _normalize_text(expected_session_id)
        or not _normalize_text(current_execution_status)
    ):
        return None
    if envelope.source != CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE:
        return None
    if _normalize_text(envelope.execution_id) != _normalize_text(expected_execution_id):
        return None
    if expected_session_id and _normalize_text(envelope.session_id) != _normalize_text(expected_session_id):
        return None
    if expected_turn_id and _normalize_text(envelope.turn_id) != _normalize_text(expected_turn_id):
        return None

    data = envelope.data
    if _normalize_text(data.get("execution_id")) != _normalize_text(expected_execution_id):
        return None
    if expected_turn_id and _normalize_text(data.get("turn_id")) != _normalize_text(expected_turn_id):
        return None

    execution_status = _normalize_text(data.get("execution_status"))
    if not execution_status or execution_status != _normalize_text(current_execution_status):
        return None
    response_projection_status = _normalize_text(data.get("response_projection_status"))
    if response_projection_status != CANONICAL_TURN_PROJECTION_RECONCILIATION_STATUS:
        return None

    supersedes_seq = data.get("supersedes_seq")
    prior_journal_seq = data.get("prior_journal_seq")
    if (
        not isinstance(supersedes_seq, int)
        or supersedes_seq < 1
        or not isinstance(prior_journal_seq, int)
        or not isinstance(envelope.seq, int)
        or prior_journal_seq != envelope.seq - 1
        or supersedes_seq >= prior_journal_seq
        or _normalize_text(data.get("superseded_event_type")) != "terminal_projection_committed"
    ):
        return None

    incident_id = _normalize_text(data.get("incident_id"))
    message_id = _normalize_text(data.get("message_id"))
    if not incident_id or not message_id:
        return None

    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    if (
        metadata.get("durable_ledger_owner") != SEMANTIC_DURABLE_LEDGER_OWNER
        or metadata.get("semantic_checkpoint") is not True
        or metadata.get("semantic_event_type")
        != JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED
        or metadata.get("semantic_checkpoint_kind") != "recovery_fact"
    ):
        return None

    receipt = data.get("projection_coverage_receipt")
    receipts = data.get("projection_coverage_receipts")
    try:
        require_verified_projection_coverage(receipt, require_persisted_rows=True)
    except ValueError:
        return None
    if not isinstance(receipts, list) or receipts != [receipt]:
        return None

    transcript = normalize_canonical_turn_transcript(data.get("canonical_turn_transcript"))
    if not transcript or transcript != receipt.get("canonical_turn_transcript"):
        return None
    persisted_rows = data.get("persisted_rows")
    if not isinstance(persisted_rows, list) or persisted_rows != receipt.get("persisted_rows"):
        return None
    if message_id != _normalize_text(persisted_rows[-1].get("message_id")):
        return None

    resolved_content = resolve_assistant_content_from_canonical_turn_transcript(
        canonical_turn_transcript=transcript,
        fallback_content=None,
    )
    if data.get("content") != resolved_content:
        return None

    return VerifiedCanonicalTurnProjectionReconciliation(
        canonical_turn_transcript=clone_json_value(transcript),
        content=clone_json_value(resolved_content),
        persisted_rows=clone_json_value(persisted_rows),
        execution_status=execution_status,
        response_projection_status=response_projection_status,
        supersedes_seq=supersedes_seq,
        prior_journal_seq=prior_journal_seq,
        incident_id=incident_id,
        message_id=message_id,
    )


__all__ = [
    "CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE",
    "CANONICAL_TURN_PROJECTION_RECONCILIATION_STATUS",
    "VerifiedCanonicalTurnProjectionReconciliation",
    "build_canonical_turn_projection_reconciliation_idempotency_key",
    "verify_canonical_turn_projection_reconciliation",
]
