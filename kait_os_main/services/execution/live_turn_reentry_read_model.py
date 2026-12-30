from __future__ import annotations

import hashlib

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Iterable, Mapping
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import extract_text, has_visible_content, to_content_parts
from kait_os_main.core.common.message_actor import (
    is_durable_actor_input_boundary_metadata,
    is_durable_owner_input_boundary_metadata,
)
from kait_os_main.core.common.payload_sanitizer import sanitize_visible_payload
from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE,
    JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
    build_terminal_projection_commit_idempotency_key,
    is_semantic_durable_event_type,
    project_execution_journal_payload_for_public,
)
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus

from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.services.execution.hitl_runtime_state import (
    build_execution_hitl_residue,
    build_execution_live_hitl_actionability,
    validate_recursion_hitl_wait_receipt,
)
from kait_os_main.services.execution.durable_transition_barrier import (
    DEFAULT_DURABLE_TRANSITION_SOURCE,
    DURABLE_TRANSITION_DATA_FIELD,
    DurableTransitionReceipt,
    transition_receipt_from_committed_journal_row,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
)
from kait_os_main.services.execution.orchestration_uow import (
    SQLAlchemyOrchestrationUnitOfWork,
)
from kait_os_main.services.execution.terminal_transition_barrier import (
    TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND,
    TERMINAL_PROJECTION_PARTICIPANT_KIND,
    TERMINAL_PROJECTION_SOURCE,
    TERMINAL_PROJECTION_TRANSITION_KIND,
    terminal_projection_participant_verifiers,
    validate_terminal_projection_receipt,
)
from kait_os_main.services.execution.canonical_turn_projection_recovery import (
    verify_canonical_turn_projection_reconciliation,
)
from kait_os_main.services.execution.pending_input_runtime_state import (
    extract_execution_pending_input_injection_revision,
    extract_execution_pending_input_injections,
)
from kait_os_main.services.execution.recovery_contracts import RecoveredExecutionEventEnvelope

from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

LIVE_TURN_REENTRY_CONTRACT_VERSION = "kait.live_turn_reentry.v1"
LIVE_TURN_REENTRY_SEQUENCE_SCOPE = "execution_journal"
DEFAULT_LIVE_TURN_REENTRY_PAGE_SIZE = 500
MAX_LIVE_TURN_REENTRY_PAGE_SIZE = 1000
LIVE_TURN_REENTRY_VISIBLE_PAYLOAD_MAX_TEXT_LEN = 50_000

_TERMINAL_EVENT_TYPES = frozenset(
    {
        "execution_completed",
        "execution_failed",
        "execution_cancelled",
        "execution_timeout",
        "pipeline_interrupted",
        "stream_error_terminalization",
    }
)
_COMMITTED_EVENT_TYPE = "terminal_projection_committed"
_CONSUMED_INPUT_INJECTION_SOURCE = "execution_runner_input_injection_consumed"

_HITL_TRANSITION_KIND = "recursion_hitl_wait_admission"
_HITL_CHECKPOINT_PARTICIPANT_KIND = "recursion_hitl_checkpoint"
_HITL_RECEIPT_FIELD = "durable_transition_receipt"
_TOOL_EVENT_TYPES = frozenset(
    {
        "tool_call_start",
        "tool_call",
        "tool_result",
        "tool_error",
        "tool_execute_on_client",
    }
)
_TERMINAL_TOOL_STATUSES = frozenset({"completed", "error", "interrupted"})
_TERMINAL_EXECUTION_STATUSES = frozenset(
    {
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.INTERRUPTED,
        ExecutionStatus.TIMEOUT,
        "cancelled",
        "canceled",
    }
)


class LiveTurnReentryFoldError(ValueError):
    """Raised when journal rows cannot be folded without violating cursor truth."""


@dataclass(frozen=True, slots=True)
class LiveTurnReentryJournalDelta:
    execution_id: str
    seq: int
    event_type: str | None
    source: str | None
    payload: dict[str, Any]
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "seq": self.seq,
            "event_type": self.event_type,
            "source": self.source,
            "payload": clone_json_value(self.payload),
            "created_at": self.created_at,
        }


@dataclass(slots=True)
class LiveTurnReentrySnapshot:
    execution_id: str
    session_id: str | None
    turn_id: str | None
    ai_instance_id: str | None
    user_id: str | None
    status: str | None
    projection_state: str
    journal_watermark: int
    terminalized: bool
    committed: bool
    completeness: str
    lanes: dict[str, list[dict[str, Any]]]
    pending_input: dict[str, Any]
    hitl: dict[str, Any]
    finality: dict[str, Any]
    updated_at: str
    gap: dict[str, int] | None = None
    ignored_event_count: int = 0
    contract_version: str = LIVE_TURN_REENTRY_CONTRACT_VERSION
    sequence_scope: str = LIVE_TURN_REENTRY_SEQUENCE_SCOPE

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "contract_version": self.contract_version,
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "ai_instance_id": self.ai_instance_id,
            "user_id": self.user_id,
            "status": self.status,
            "projection_state": self.projection_state,
            "journal_watermark": self.journal_watermark,
            "sequence_scope": self.sequence_scope,
            "terminalized": self.terminalized,
            "committed": self.committed,
            "completeness": self.completeness,
            "lanes": clone_json_value(self.lanes),
            "pending_input": clone_json_value(self.pending_input),
            "hitl": clone_json_value(self.hitl),
            "finality": clone_json_value(self.finality),
            "updated_at": self.updated_at,
            "ignored_event_count": self.ignored_event_count,
        }
        if self.gap is not None:
            payload["gap"] = clone_json_value(self.gap)
        return payload


@dataclass(frozen=True, slots=True)
class _RecoveredJournalEvidence:
    envelope: RecoveredExecutionEventEnvelope
    journal_event_id: str | None = None
    idempotency_key: str | None = None


@dataclass(slots=True)
class _FoldAccumulator:
    execution_id: str
    session_id: str | None
    ai_instance_id: str | None
    user_id: str | None
    turn_id: str | None
    status: str | None
    journal_watermark: int = 0
    terminalized: bool = False
    committed: bool = False

    committed_transition_cut: dict[str, Any] | None = None
    terminal_event_type: str | None = None
    terminal_reason: str | None = None

    terminal_transition_receipt: DurableTransitionReceipt | None = None
    terminal_validation_status: str = "missing"
    terminal_validation_reason: str = "no structurally valid terminal DTT marker was observed"
    terminal_validation_current_tail_seq: int | None = None
    assistant_lane: list[dict[str, Any]] = field(default_factory=list)
    tools_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_order: list[str] = field(default_factory=list)
    workers_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    worker_order: list[str] = field(default_factory=list)

    parallel_by_group_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    parallel_order: list[str] = field(default_factory=list)
    steering_lane: list[dict[str, Any]] = field(default_factory=list)
    closed_steering_turns: list[dict[str, Any]] = field(default_factory=list)
    latest_steering_has_transcript_boundary: bool = False
    execution_progress_lane: list[dict[str, Any]] = field(default_factory=list)
    gap: dict[str, int] | None = None
    ignored_event_count: int = 0
    latest_created_at: datetime | None = None
    ordered_projection_by_key: dict[str, dict[str, Any]] = field(default_factory=dict)
    ordered_projection_keys: list[str] = field(default_factory=list)
    latest_assistant_transcript_lane: list[dict[str, Any]] = field(default_factory=list)
    latest_assistant_transcript_is_owner_local: bool = False
    closed_assistant_lane_prefix: list[dict[str, Any]] = field(default_factory=list)
    closed_assistant_boundary_prefix: list[dict[str, Any]] = field(default_factory=list)
    closed_assistant_visual_fallback: list[dict[str, Any]] = field(default_factory=list)



def _sanitize_reentry_visible_payload(value: Any) -> Any:
    return sanitize_visible_payload(
        clone_json_value(value),
        max_text_len=LIVE_TURN_REENTRY_VISIBLE_PAYLOAD_MAX_TEXT_LEN,
    )


def _upsert_ordered_projection(
    acc: _FoldAccumulator,
    *,
    key: str,
    kind: str,
    journal_seq: int | None,
    item: dict[str, Any],
    identity: str | None = None,
) -> None:
    existing = acc.ordered_projection_by_key.get(key)
    projected = {
        "kind": kind,
        "journal_seq": journal_seq,
        "first_journal_seq": (
            existing.get("first_journal_seq")
            if isinstance(existing, Mapping)
            else journal_seq
        ),
        "item": clone_json_value(item),
    }
    if identity is not None:
        projected["identity"] = identity
    if existing is None:
        acc.ordered_projection_keys.append(key)
    acc.ordered_projection_by_key[key] = projected


_ASSISTANT_PIECE_KEY_PREFIX = "assistant_piece:"


def _match_assistant_projection(
    acc: _FoldAccumulator,
    item: Mapping[str, object],
    candidates: list[str],
) -> str | None:
    identity = _assistant_lane_item_identity(item)
    text = extract_text(item.get("content")).strip()
    cumulative_key = None
    for key in candidates:
        projected = acc.ordered_projection_by_key.get(key)
        existing = projected.get("item") if isinstance(projected, Mapping) else None
        if isinstance(existing, Mapping):
            if _assistant_lane_item_identity(existing) == identity:
                return key
            if (
                text
                and key.startswith(_ASSISTANT_PIECE_KEY_PREFIX)
                and extract_text(existing.get("content")).strip() == text
            ):
                return key
        if cumulative_key is None and not key.startswith(_ASSISTANT_PIECE_KEY_PREFIX):
            cumulative_key = key
    return cumulative_key


def _replace_assistant_projection(
    acc: _FoldAccumulator,
    lane: list[dict[str, Any]],
    *,
    journal_seq: int | None,
    supersedes_pieces: bool = False,
) -> None:
    unmatched = [
        key
        for key in acc.ordered_projection_keys
        if (acc.ordered_projection_by_key.get(key) or {}).get("kind") == "assistant"
    ]
    for position, item in enumerate(lane):
        key = _match_assistant_projection(acc, item, unmatched)
        if key is not None:
            unmatched.remove(key)
        else:
            key = f"assistant:{position}"
            if key in acc.ordered_projection_by_key:
                key = f"{key}:{journal_seq}"
        _upsert_ordered_projection(
            acc, key=key, kind="assistant", journal_seq=journal_seq, item=item
        )
    removed = {
        key
        for key in unmatched
        if supersedes_pieces or not key.startswith(_ASSISTANT_PIECE_KEY_PREFIX)
    }
    for key in removed:
        acc.ordered_projection_by_key.pop(key, None)
    acc.ordered_projection_keys = [key for key in acc.ordered_projection_keys if key not in removed]


def _apply_assistant_text_piece_event(
    acc: _FoldAccumulator,
    envelope: RecoveredExecutionEventEnvelope,
) -> bool:
    data = envelope.data
    piece_id = _normalize_text(data.get("piece_id"))
    content = data.get("content")
    if not piece_id or not has_visible_content(content):
        return False
    item: dict[str, object] = {"piece_id": piece_id, "content": clone_json_value(content)}
    if isinstance((round_index := data.get("round_index")), int):
        item["round_index"] = round_index
    if isinstance((tool_call_ids := data.get("tool_call_ids")), list):
        item["tool_call_ids"] = [text for value in tool_call_ids if (text := str(value or "").strip())]
    _upsert_ordered_projection(
        acc,
        key=f"{_ASSISTANT_PIECE_KEY_PREFIX}{piece_id}",
        kind="assistant",
        journal_seq=envelope.seq,
        item=item,
        identity=piece_id,
    )
    return True


def _assistant_content_identity(value: Any) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for raw_part in to_content_parts(value):
        if not isinstance(raw_part, Mapping) or not has_visible_content(raw_part):
            continue
        part_type = _normalize_status(raw_part.get("type")) or "text"
        if part_type == "text":
            # UCF explicitly permits both a bare string and a text-part list.
            # Provider-only decorations do not create a different visual row.
            parts.append({"type": "text", "text": extract_text(dict(raw_part))})
            continue
        normalized_part = clone_json_value(dict(raw_part))
        normalized_part["type"] = part_type
        parts.append(normalized_part)
    return parts


def _assistant_lane_item_identity(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "content": _assistant_content_identity(item.get("content")),
        "tool_calls": (
            clone_json_value(item.get("tool_calls"))
            if isinstance(item.get("tool_calls"), list)
            else []
        ),
        "name": _normalize_text(item.get("name")),
    }


def _assistant_lane_common_prefix_length(
    lane: list[dict[str, Any]],
    prefix: list[dict[str, Any]],
) -> int:
    return next(
        (
            index
            for index, (item, expected) in enumerate(zip(lane, prefix, strict=False))
            if _assistant_lane_item_identity(item) != _assistant_lane_item_identity(expected)
        ),
        min(len(lane), len(prefix)),
    )


def _assistant_lane_has_edge(
    lane: list[dict[str, Any]],
    edge: list[dict[str, Any]],
    *,
    suffix: bool = False,
) -> bool:
    if not edge or len(lane) < len(edge):
        return False
    candidate = lane[-len(edge) :] if suffix else lane[: len(edge)]
    return _assistant_lane_common_prefix_length(candidate, edge) == len(edge)


def _capture_closed_assistant_lane_prefix(acc: _FoldAccumulator) -> None:
    transcript = acc.latest_assistant_transcript_lane
    owner_local = acc.latest_assistant_transcript_is_owner_local
    acc.latest_assistant_transcript_lane = []
    acc.latest_assistant_transcript_is_owner_local = False
    visual = [
        clone_json_value(dict(item))
        for key in acc.ordered_projection_keys
        if isinstance((projection := acc.ordered_projection_by_key.get(key)), Mapping)
        and projection.get("kind") == "assistant"
        and isinstance((item := projection.get("item")), Mapping)
    ]
    prior = acc.closed_assistant_lane_prefix
    acc.closed_assistant_boundary_prefix = clone_json_value(visual or transcript)
    if transcript:
        if owner_local:
            # This interval is independent even if its entire transcript equals
            # that of a previous owner. Preserve its occurrence in the prefix.
            prior.extend(transcript)
        elif not prior or _assistant_lane_has_edge(transcript, prior):
            acc.closed_assistant_lane_prefix = transcript
        elif not _assistant_lane_has_edge(prior, transcript):
            prior.extend(transcript)
        acc.closed_assistant_visual_fallback = (
            [] if _assistant_lane_has_edge(transcript, visual, suffix=True) else visual
        )
        return
    prior.extend(visual)
    acc.closed_assistant_visual_fallback = []


def _assistant_visual_lane_after_latest_steering(
    acc: _FoldAccumulator,
    lane: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not acc.steering_lane:
        return lane
    matched = 0
    for prefix in (acc.closed_assistant_lane_prefix, acc.closed_assistant_boundary_prefix):
        overlap = _assistant_lane_common_prefix_length(lane, prefix)
        if overlap and overlap in {len(prefix), len(lane)}:
            matched = overlap
            break
    if not matched:
        return lane
    visual = lane[matched:]
    fallback = acc.closed_assistant_visual_fallback
    if visual and fallback:
        overlap = _assistant_lane_common_prefix_length(visual, fallback)
        if overlap in {len(fallback), len(visual)}:
            return visual[overlap:]
    return visual


def _apply_assistant_lane(
    acc: _FoldAccumulator,
    lane: list[dict[str, Any]],
    *,
    journal_seq: int | None,
    canonical: bool,
    project: bool = True,
    owner_local: bool = False,
) -> None:
    acc.assistant_lane = lane
    if canonical:
        acc.latest_assistant_transcript_lane = clone_json_value(lane)
        acc.latest_assistant_transcript_is_owner_local = owner_local
    if project:
        _replace_assistant_projection(
            acc,
            lane if owner_local else _assistant_visual_lane_after_latest_steering(acc, lane),
            journal_seq=journal_seq,
            supersedes_pieces=canonical,
        )


def _normalize_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None



def _normalize_status(value: Any) -> str | None:
    normalized = _normalize_text(value)
    return normalized.lower() if normalized else None



def _datetime_to_iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.isoformat()
    return _normalize_text(value)



def _row_text(row: object, field_name: str) -> str | None:
    value = row.get(field_name) if isinstance(row, Mapping) else getattr(row, field_name, None)
    return _normalize_text(value)



def _recovered_journal_evidence(raw_event: object) -> _RecoveredJournalEvidence:
    return _RecoveredJournalEvidence(
        envelope=RecoveredExecutionEventEnvelope.from_event(raw_event),  # type: ignore[arg-type]
        journal_event_id=_row_text(raw_event, "journal_id"),
        idempotency_key=_row_text(raw_event, "idempotency_key"),
    )



def _receipt_participant_kinds(receipt: DurableTransitionReceipt) -> set[str]:
    return {ref.kind for ref in receipt.participant_refs}



def _assert_terminal_transition_receipt_contract(
    receipt: DurableTransitionReceipt,
    *,
    source: Any,
) -> None:
    occurrence = receipt.turn_id or "execution"
    if (
        _normalize_text(source) != TERMINAL_PROJECTION_SOURCE
        or receipt.idempotency_key
        != build_terminal_projection_commit_idempotency_key(
            execution_id=receipt.execution_id,
            turn_id=receipt.turn_id,
        )
        or receipt.transition_kind != TERMINAL_PROJECTION_TRANSITION_KIND
        or receipt.transition_id
        != f"terminal-projection:{receipt.execution_id}:{occurrence}"
        or receipt.journal_event_type != _COMMITTED_EVENT_TYPE
        or receipt.semantic_kind != TERMINAL_PROJECTION_TRANSITION_KIND
        or receipt.predecessor_seq != receipt.committed_seq - 1
        or not _receipt_participant_kinds(receipt).issubset(
            {
                TERMINAL_PROJECTION_PARTICIPANT_KIND,
                TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND,
            }
        )
        or TERMINAL_PROJECTION_PARTICIPANT_KIND
        not in _receipt_participant_kinds(receipt)
    ):
        raise ValueError("terminal projection commit receipt does not match the canonical transition contract")


def _terminal_transition_receipt_from_evidence(
    evidence: _RecoveredJournalEvidence,
) -> DurableTransitionReceipt:
    envelope = evidence.envelope
    receipt = transition_receipt_from_committed_journal_row(
        {
            "journal_id": evidence.journal_event_id,
            "idempotency_key": evidence.idempotency_key,
            "execution_id": envelope.execution_id,
            "session_id": envelope.session_id,
            "user_id": envelope.user_id,
            "ai_instance_id": envelope.ai_instance_id,
            "turn_id": envelope.turn_id,
            "seq": envelope.seq,
            "event_type": envelope.event_type,
            "source": envelope.source,
            "payload": envelope.payload,
            "created_at": envelope.created_at,
        }
    )
    _assert_terminal_transition_receipt_contract(receipt, source=envelope.source)
    return receipt



def _canonical_hitl_actionability(
    hitl_actionability: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(hitl_actionability, dict):
        return None
    receipt_data = hitl_actionability.get(_HITL_RECEIPT_FIELD)
    if not isinstance(receipt_data, Mapping):
        return None
    try:
        receipt = transition_receipt_from_dict(receipt_data)
    except (TypeError, ValueError):
        return None
    participant_kinds = _receipt_participant_kinds(receipt)
    if (
        receipt.transition_kind != _HITL_TRANSITION_KIND
        or receipt.journal_event_type != _HITL_TRANSITION_KIND
        or receipt.semantic_kind != _HITL_TRANSITION_KIND
        or receipt.execution_id
        != _normalize_text(hitl_actionability.get("execution_id"))
        or receipt.session_id
        != _normalize_text(hitl_actionability.get("session_id"))
        or not {"execution_state", _HITL_CHECKPOINT_PARTICIPANT_KIND}.issubset(
            participant_kinds
        )
    ):
        return None
    canonical = clone_json_value(hitl_actionability)
    canonical[_HITL_RECEIPT_FIELD] = transition_receipt_to_dict(receipt)
    return canonical



def _stable_event_fingerprint(envelope: RecoveredExecutionEventEnvelope) -> str:
    return safe_json_dumps(
        {
            "event_type": envelope.event_type,
            "payload": envelope.payload,
        },
        sort_keys=True,
        ensure_ascii=False,
    )



def _normalize_journal_evidence(
    events: Iterable[object],
    *,
    execution_id: str,
) -> list[_RecoveredJournalEvidence]:
    by_seq: dict[int, tuple[str, _RecoveredJournalEvidence]] = {}
    for raw_event in events:
        evidence = _recovered_journal_evidence(raw_event)
        envelope = evidence.envelope
        if envelope.execution_id and envelope.execution_id != execution_id:
            continue
        if envelope.seq is None or envelope.seq < 1:
            continue
        fingerprint = _stable_event_fingerprint(envelope)
        existing = by_seq.get(envelope.seq)
        if existing is not None:
            if existing[0] != fingerprint:
                raise LiveTurnReentryFoldError(
                    f"conflicting duplicate journal seq: execution_id={execution_id} seq={envelope.seq}"
                )
            if (
                existing[1].journal_event_id is None
                and evidence.journal_event_id is not None
            ):
                by_seq[envelope.seq] = (fingerprint, evidence)
            continue
        by_seq[envelope.seq] = (fingerprint, evidence)
    return [by_seq[seq][1] for seq in sorted(by_seq)]




def _assistant_lane_from_transcript(raw_transcript: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_transcript, list):
        return []
    lane: list[dict[str, Any]] = []
    for index, item in enumerate(raw_transcript):
        if not isinstance(item, Mapping):
            continue
        role = _normalize_status(item.get("role"))
        if role != "assistant":
            continue
        entry: dict[str, Any] = {
            "lane_index": index,
            "content": clone_json_value(item.get("content")),
        }
        if isinstance(item.get("tool_calls"), list):
            entry["tool_calls"] = clone_json_value(item.get("tool_calls"))
        name = _normalize_text(item.get("name"))
        if name:
            entry["name"] = name
        if has_visible_content(entry.get("content")) or entry.get("tool_calls"):
            lane.append(entry)
    return lane



def _assistant_lane_from_content(content: Any) -> list[dict[str, Any]]:
    if not has_visible_content(content):
        return []
    return [{"lane_index": 0, "content": clone_json_value(content)}]


def _canonical_payload_digest(value: Any) -> str:
    return hashlib.sha256(
        safe_json_dumps(
            clone_json_value(value),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


async def _load_verified_hitl_pre_wait_assistant_lane(
    db: AsyncSession,
    *,
    hitl_actionability: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Load the assistant seed owned by the validated recursion HITL checkpoint.

    The wait-admission journal row intentionally carries only a transcript digest.
    Visible pre-wait prose therefore has to be read from the checkpoint participant,
    but only after the actionability receipt has been freshly validated at the exact
    journal tail and the persisted payload still matches that participant digest.
    """

    canonical = _canonical_hitl_actionability(hitl_actionability)
    if canonical is None or _normalize_status(canonical.get("validation_status")) != "valid":
        return []
    receipt_data = canonical.get(_HITL_RECEIPT_FIELD)
    if not isinstance(receipt_data, Mapping):
        return []
    try:
        receipt = transition_receipt_from_dict(receipt_data)
    except (TypeError, ValueError):
        return []
    checkpoint_refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == _HITL_CHECKPOINT_PARTICIPANT_KIND
    ]
    if len(checkpoint_refs) != 1:
        return []
    ref = checkpoint_refs[0]
    row = await db.get(CheckpointRecord, ref.stable_id)
    if row is None or _normalize_text(getattr(row, "namespace", None)) != "recursion":
        return []
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        return []
    stored_receipt = payload.get(_HITL_RECEIPT_FIELD)
    if not isinstance(stored_receipt, Mapping):
        return []
    core_payload = dict(payload)
    core_payload.pop(_HITL_RECEIPT_FIELD, None)
    if (
        _normalize_text(core_payload.get("execution_id")) != receipt.execution_id
        or _normalize_text(core_payload.get("turn_id")) != receipt.turn_id
        or _normalize_text(getattr(row, "session_id", None)) != receipt.session_id
        or _normalize_text(getattr(row, "user_id", None)) != receipt.user_id
        or _normalize_text(getattr(row, "ai_instance_id", None)) != receipt.ai_instance_id
        or not ref.digest
        or _canonical_payload_digest(core_payload) != ref.digest
    ):
        return []
    try:
        if transition_receipt_to_dict(transition_receipt_from_dict(stored_receipt)) != transition_receipt_to_dict(receipt):
            return []
    except (TypeError, ValueError):
        return []
    return _assistant_lane_from_transcript(core_payload.get("pre_wait_transcript"))



def _apply_assistant_event(acc: _FoldAccumulator, envelope: RecoveredExecutionEventEnvelope) -> None:
    # The abort checkpoint contains the current generation; the pre-steering
    # flush uses ResponseProcessor's latest-durable-boundary slice. Neither is
    # execution-cumulative, so equality with an earlier owner is not overlap.
    event_source = (envelope.event_type, envelope.source)
    owner_local = event_source == ("partial_content", "recursion_abort_partial_content") or (
        event_source == ("assistant_stream_progress", "recursion_input_injection_flush")
        and (not acc.steering_lane or acc.latest_steering_has_transcript_boundary)
    )
    transcript_lane = _assistant_lane_from_transcript(envelope.data.get("canonical_turn_transcript"))
    if transcript_lane:
        _apply_assistant_lane(
            acc, transcript_lane, journal_seq=envelope.seq, canonical=True, owner_local=owner_local
        )
        return
    content_lane = _assistant_lane_from_content(envelope.data.get("content"))
    if content_lane:
        _apply_assistant_lane(
            acc, content_lane, journal_seq=envelope.seq, canonical=False,
            owner_local=envelope.event_type == "partial_content",
        )



def _tool_identity(data: Mapping[str, Any]) -> str | None:
    return _normalize_text(data.get("tool_call_id") or data.get("tool_use_id") or data.get("id"))



def _find_nested_mapping_value(value: Any, key: str, *, depth: int = 0) -> Any:
    if depth > 5 or not isinstance(value, Mapping):
        return None
    if value.get(key) is not None:
        return value.get(key)
    for nested_key in ("result", "output", "data", "payload"):
        found = _find_nested_mapping_value(value.get(nested_key), key, depth=depth + 1)
        if found is not None:
            return found
    return None


def _is_background_tool_result_running(data: Mapping[str, Any]) -> bool:
    result = data.get("result") if data.get("result") is not None else data.get("output")
    command_id = _normalize_text(_find_nested_mapping_value(result, "command_id"))
    result_status = _normalize_status(_find_nested_mapping_value(result, "status"))
    return bool(command_id and result_status == "running")


def _infer_tool_status(event_type: str, data: Mapping[str, Any]) -> str:
    explicit = _normalize_status(data.get("status"))
    if event_type == "tool_error" or bool(data.get("is_error")):
        return "error"
    if event_type == "tool_result":
        if explicit in {"error", "failed"}:
            return "error"
        if explicit in {"interrupted", "cancelled", "canceled"}:
            return "interrupted"
        if _is_background_tool_result_running(data):
            return "running"
        return "completed"
    if event_type == "tool_execute_on_client" and explicit in _TERMINAL_TOOL_STATUSES:
        return explicit
    if explicit in _TERMINAL_TOOL_STATUSES:
        return explicit
    return "running"



def _apply_tool_event(acc: _FoldAccumulator, envelope: RecoveredExecutionEventEnvelope) -> None:
    data = envelope.data
    tool_call_id = _tool_identity(data)
    if not tool_call_id:
        acc.ignored_event_count += 1
        return

    incoming_status = _infer_tool_status(envelope.event_type or "", data)
    existing = acc.tools_by_id.get(tool_call_id)
    if existing is not None and existing.get("status") in _TERMINAL_TOOL_STATUSES and incoming_status == "running":
        return

    next_tool = dict(existing or {})
    next_tool.update(
        {
            "tool_call_id": tool_call_id,
            "tool_name": _normalize_text(data.get("tool_name") or data.get("name")),
            "status": incoming_status,
            "journal_seq": envelope.seq,
            "source_event": envelope.event_type,
        }
    )
    if data.get("arguments") is not None:
        next_tool["arguments"] = _sanitize_reentry_visible_payload(data.get("arguments"))
    if data.get("tool_args") is not None:
        next_tool["tool_args"] = _sanitize_reentry_visible_payload(data.get("tool_args"))
    if data.get("result") is not None:
        next_tool["result"] = _sanitize_reentry_visible_payload(data.get("result"))
    if data.get("output") is not None:
        next_tool["result"] = _sanitize_reentry_visible_payload(data.get("output"))
    if data.get("error") is not None:
        next_tool["error"] = _sanitize_reentry_visible_payload(data.get("error"))
    for key in (
        "step",
        "iteration",
        "group_id",
        "processor_name",
        "error_code",
        "output_type",
        "hide_tool_call",
        "saved_images",
        "saved_videos",
        "saved_audios",
        "artifact_data",
        "stream_payload_sanitized",
        "stream_projection_full_result_ssot",
        "stream_payload_policy",
        "tool_result_budget",
    ):
        if data.get(key) is not None:
            next_tool[key] = clone_json_value(data.get(key))
    next_tool = {key: value for key, value in next_tool.items() if value is not None}

    if existing is None:
        acc.tool_order.append(tool_call_id)
    acc.tools_by_id[tool_call_id] = next_tool
    ordered_key = f"tool:{tool_call_id}"
    if existing is None or ordered_key in acc.ordered_projection_by_key:
        _upsert_ordered_projection(
            acc,
            key=f"tool:{tool_call_id}",
            kind="tool",
            identity=tool_call_id,
            journal_seq=envelope.seq,
            item=next_tool,
        )



def _worker_identity(data: Mapping[str, Any]) -> str | None:
    return _normalize_text(
        data.get("worker_execution_id")
        or data.get("ticket_id")
        or data.get("child_execution_id")
    )



def _apply_worker_event(acc: _FoldAccumulator, envelope: RecoveredExecutionEventEnvelope) -> None:
    data = envelope.data
    identity = _worker_identity(data)
    if not identity:
        acc.ignored_event_count += 1
        return
    existing = acc.workers_by_id.get(identity)
    next_worker = dict(existing or {})
    next_worker.update(
        {
            "worker_execution_id": _normalize_text(data.get("worker_execution_id")) or identity,
            "ticket_id": _normalize_text(data.get("ticket_id")),
            "tool_call_id": _normalize_text(data.get("tool_call_id")),
            "tool_name": _normalize_text(data.get("tool_name")),
            "status": _normalize_status(data.get("worker_status") or data.get("status")),
            "result": _sanitize_reentry_visible_payload(data.get("result")),
            "journal_seq": envelope.seq,
            "source_event": envelope.event_type,
        }
    )
    studio_segments = data.get("studio_segments")
    if not isinstance(studio_segments, list):
        nested_result = data.get("result")
        if isinstance(nested_result, Mapping):
            nested_data = nested_result.get("data")
            if isinstance(nested_data, Mapping) and isinstance(nested_data.get("studio_segments"), list):
                studio_segments = nested_data.get("studio_segments")
    if isinstance(studio_segments, list):
        next_worker["studio_segments"] = _sanitize_reentry_visible_payload(studio_segments)
    for key in ("worker_started_at", "worker_completed_at", "worker_elapsed_ms", "result_digest"):
        if data.get(key) is not None:
            next_worker[key] = clone_json_value(data.get(key))
    next_worker = {key: value for key, value in next_worker.items() if value is not None}
    if existing is None:
        acc.worker_order.append(identity)
    acc.workers_by_id[identity] = next_worker
    ordered_key = f"worker:{identity}"
    if existing is None or ordered_key in acc.ordered_projection_by_key:
        _upsert_ordered_projection(
            acc,
            key=f"worker:{identity}",
            kind="worker",
            identity=identity,
            journal_seq=envelope.seq,
            item=next_worker,
        )



def _apply_parallel_event(acc: _FoldAccumulator, envelope: RecoveredExecutionEventEnvelope) -> None:
    data = envelope.data
    group_id = _normalize_text(data.get("group_id"))
    if not group_id:
        acc.ignored_event_count += 1
        return
    group = dict(acc.parallel_by_group_id.get(group_id) or {"group_id": group_id, "branches": []})
    branches_by_id = {
        str(branch.get("branch_id")): dict(branch)
        for branch in group.get("branches", [])
        if isinstance(branch, Mapping) and branch.get("branch_id")
    }
    if envelope.event_type == "parallel_group_start":
        group.update(
            {
                "status": "running",
                "expected_nodes": clone_json_value(data.get("expected_nodes")) if isinstance(data.get("expected_nodes"), list) else [],
                "expected_count": data.get("expected_count"),
                "merge_node": _normalize_text(data.get("merge_node")),
                "parallel_source": _normalize_text(data.get("parallel_source")),
                "start_journal_seq": envelope.seq,
            }
        )
    elif envelope.event_type == "parallel_branch_terminal":
        branch_id = _normalize_text(data.get("branch_id"))
        if not branch_id:
            acc.ignored_event_count += 1
            return
        branches_by_id[branch_id] = {
            "branch_id": branch_id,
            "node_id": _normalize_text(data.get("node_id")),
            "status": _normalize_status(data.get("status")),
            "suspended_at": _normalize_text(data.get("suspended_at")),
            "awaiting_sources": clone_json_value(data.get("awaiting_sources")) if isinstance(data.get("awaiting_sources"), list) else [],
            "has_error": bool(data.get("has_error")),
            "journal_seq": envelope.seq,
        }
    elif envelope.event_type == "parallel_group_terminal":
        group.update(
            {
                "status": "terminal",
                "terminal_count": data.get("terminal_count"),
                "completed_count": data.get("completed_count"),
                "suspended_count": data.get("suspended_count"),
                "failed_count": data.get("failed_count"),
                "cancelled_count": data.get("cancelled_count"),
                "merge_node": _normalize_text(data.get("merge_node")),
                "merge_applied": bool(data.get("merge_applied")),
                "terminal_journal_seq": envelope.seq,
            }
        )
    group["branches"] = list(branches_by_id.values())
    group["journal_seq"] = envelope.seq
    if group_id not in acc.parallel_by_group_id:
        acc.parallel_order.append(group_id)
    acc.parallel_by_group_id[group_id] = {key: value for key, value in group.items() if value is not None}


def _steering_boundary_message_id(evidence: _RecoveredJournalEvidence) -> str | None:
    envelope = evidence.envelope
    if (
        evidence.journal_event_id is None
        or envelope.source != _CONSUMED_INPUT_INJECTION_SOURCE
        or envelope.payload.get("source") != _CONSUMED_INPUT_INJECTION_SOURCE
    ):
        return None
    metadata = envelope.metadata
    if not (
        metadata.get("durable_owner_input_boundary") is True
        or metadata.get("durable_actor_input_boundary") is True
    ):
        return None
    # The consumed producer supplies no top-level message_id. JournalWriter
    # writes it onto this persisted fact when its boundary projection succeeds.
    message_id = _normalize_text(envelope.data.get("message_id"))
    try:
        return str(UUID(message_id)) if message_id else None
    except ValueError:
        return None


def _apply_steering_event(acc: _FoldAccumulator, evidence: _RecoveredJournalEvidence) -> None:
    envelope = evidence.envelope
    data = envelope.data
    entry = {
        "journal_seq": envelope.seq,
        "source_event": envelope.event_type,
        "user_message": clone_json_value(data.get("user_message")),
        "text": _normalize_text(data.get("text")),
        "attachments": clone_json_value(data.get("attachments")) if isinstance(data.get("attachments"), list) else [],
        "metadata": clone_json_value(data.get("metadata")) if isinstance(data.get("metadata"), dict) else {},
    }
    acc.steering_lane.append(entry)
    metadata = entry["metadata"]
    acc.latest_steering_has_transcript_boundary = (
        envelope.source == _CONSUMED_INPUT_INJECTION_SOURCE
        and (
            (metadata.get("durable_owner_input_boundary") is True
             and is_durable_owner_input_boundary_metadata(metadata))
            or is_durable_actor_input_boundary_metadata(metadata)
        )
    )
    boundary = dict(entry)
    if (message_id := _steering_boundary_message_id(evidence)) is not None:
        boundary["message_id"] = message_id
    # Transfer only this owner's already-projected entries. Ordered entries own
    # their payloads and are replaced, never mutated by later journal facts.
    # The preceding steering marker starts this interval; it is not part of it.
    acc.closed_steering_turns.append({
        "boundary": boundary,
        "ordered": [
            projected
            for key in acc.ordered_projection_keys
            if (projected := acc.ordered_projection_by_key[key])["kind"] != "steering"
        ],
    })
    _capture_closed_assistant_lane_prefix(acc)

    # The journal and role-grouped lanes are execution-level cumulative evidence,
    # but ordered is the visual owner lane hydrated into the current assistant.
    # A steering injection closes the previous visual owner even though the same
    # execution continues. Keep a boundary marker so an empty post-steering lane
    # cannot fall back to cumulative pre-steering assistant/tool/worker rows.
    acc.ordered_projection_by_key.clear()
    acc.ordered_projection_keys.clear()
    _upsert_ordered_projection(
        acc,
        key=f"steering:{envelope.seq}",
        kind="steering",
        journal_seq=envelope.seq,
        item=entry,
    )



def _apply_execution_progress(acc: _FoldAccumulator, envelope: RecoveredExecutionEventEnvelope) -> None:
    data = envelope.data
    status = _normalize_status(data.get("status"))
    if envelope.event_type == "execution_started" and status is None:
        status = ExecutionStatus.RUNNING
    if status:
        acc.status = status
    reason = _normalize_text(data.get("reason") or data.get("interrupt_reason"))
    acc.execution_progress_lane.append(
        {
            "journal_seq": envelope.seq,
            "source_event": envelope.event_type,
            "status": status,
            "reason": reason,
        }
    )



def _apply_terminal_event(acc: _FoldAccumulator, envelope: RecoveredExecutionEventEnvelope) -> None:
    data = envelope.data
    acc.terminalized = True
    acc.terminal_event_type = envelope.event_type
    acc.terminal_reason = _normalize_text(data.get("reason") or data.get("interrupt_reason"))
    explicit_status = _normalize_status(data.get("status"))
    if explicit_status:
        acc.status = explicit_status
    elif envelope.event_type == "execution_completed":
        acc.status = ExecutionStatus.COMPLETED
    elif envelope.event_type == "execution_failed":
        acc.status = ExecutionStatus.FAILED
    elif envelope.event_type == "execution_timeout":
        acc.status = ExecutionStatus.TIMEOUT
    elif envelope.event_type in {"execution_cancelled", "pipeline_interrupted", "stream_error_terminalization"}:
        acc.status = ExecutionStatus.INTERRUPTED

    transcript_lane = _assistant_lane_from_transcript(data.get("canonical_turn_transcript"))
    if transcript_lane:
        _apply_assistant_lane(
            acc,
            transcript_lane,
            journal_seq=envelope.seq,
            canonical=True,
            project=not acc.committed,
        )



def _terminal_transition_marker_summary(
    envelope: RecoveredExecutionEventEnvelope,
) -> dict[str, Any] | None:
    marker = envelope.data.get(DURABLE_TRANSITION_DATA_FIELD)
    if not isinstance(marker, Mapping) or envelope.seq is None or envelope.seq < 1:
        return None
    participant_refs = marker.get("participant_refs")
    participant_kinds = {
        _normalize_text(ref.get("kind"))
        for ref in participant_refs
        if isinstance(ref, Mapping)
    } if isinstance(participant_refs, list) else set()
    occurrence = _normalize_text(envelope.turn_id) or "execution"
    transition_id = _normalize_text(marker.get("transition_id"))
    transition_kind = _normalize_text(marker.get("transition_kind"))
    semantic_kind = _normalize_text(marker.get("semantic_kind"))
    predecessor_seq = marker.get("expected_predecessor_seq")
    if (
        transition_kind != TERMINAL_PROJECTION_TRANSITION_KIND
        or semantic_kind != TERMINAL_PROJECTION_TRANSITION_KIND
        or transition_id
        != f"terminal-projection:{_normalize_text(envelope.execution_id)}:{occurrence}"
        or _normalize_text(envelope.source) != TERMINAL_PROJECTION_SOURCE
        or _normalize_text(marker.get("idempotency_key"))
        != build_terminal_projection_commit_idempotency_key(
            execution_id=envelope.execution_id,
            turn_id=envelope.turn_id,
        )
        or not participant_kinds.issubset(
            {
                TERMINAL_PROJECTION_PARTICIPANT_KIND,
                TERMINAL_PROJECTION_COVERAGE_PACKET_PARTICIPANT_KIND,
            }
        )
        or TERMINAL_PROJECTION_PARTICIPANT_KIND not in participant_kinds
        or _normalize_text(marker.get("participant_digest")) is None
        or _normalize_text(marker.get("transition_payload_digest")) is None
        or (
            predecessor_seq is not None
            and (
                not isinstance(predecessor_seq, int)
                or predecessor_seq < 0
                or envelope.seq != predecessor_seq + 1
            )
        )
    ):
        return None
    return {
        "transition_kind": transition_kind,
        "transition_id": transition_id,
        "idempotency_key": _normalize_text(marker.get("idempotency_key")),
        "execution_id": _normalize_text(envelope.execution_id),
        "turn_id": _normalize_text(envelope.turn_id),
        "journal_event_type": envelope.event_type,
        "semantic_kind": semantic_kind,
        "committed_seq": envelope.seq,
        "predecessor_seq": (
            predecessor_seq if predecessor_seq is not None else envelope.seq - 1
        ),
        "process_generation": _normalize_text(marker.get("process_generation")),
        "participant_kinds": sorted(kind for kind in participant_kinds if kind),
        "participant_digest": _normalize_text(marker.get("participant_digest")),
        "transition_payload_digest": _normalize_text(
            marker.get("transition_payload_digest")
        ),
    }


def _apply_committed_event(
    acc: _FoldAccumulator,
    evidence: _RecoveredJournalEvidence,
) -> bool:
    envelope = evidence.envelope
    try:
        receipt = _terminal_transition_receipt_from_evidence(evidence)
    except (TypeError, ValueError) as exc:
        marker_summary = _terminal_transition_marker_summary(envelope)
        if marker_summary is None:
            acc.terminal_validation_status = "rejected_transport"
            acc.terminal_validation_reason = str(exc)
            return False
        acc.terminalized = True
        acc.committed = True
        acc.committed_transition_cut = marker_summary
        acc.terminal_validation_status = "structural_only"
        acc.terminal_validation_reason = (
            "canonical DTT marker observed; receipt identity and fresh DB validation unavailable"
        )
    else:
        acc.terminalized = True
        acc.committed = True
        acc.terminal_transition_receipt = receipt
        acc.committed_transition_cut = transition_receipt_to_dict(receipt)
        acc.terminal_validation_status = "transport_valid"
        acc.terminal_validation_reason = (
            "canonical receipt transport parsed; fresh DB validation was not performed"
        )
    acc.terminal_event_type = envelope.event_type
    explicit_status = _normalize_status(envelope.data.get("status"))
    if explicit_status:
        acc.status = explicit_status
    transcript_lane = _assistant_lane_from_transcript(envelope.data.get("canonical_turn_transcript"))
    if transcript_lane:
        _apply_assistant_lane(
            acc, transcript_lane, journal_seq=envelope.seq, canonical=True
        )
    return True


def _apply_canonical_turn_projection_reconciliation(
    acc: _FoldAccumulator,
    envelope: RecoveredExecutionEventEnvelope,
) -> bool:
    reconciliation = verify_canonical_turn_projection_reconciliation(
        envelope,
        expected_execution_id=acc.execution_id,
        expected_turn_id=acc.turn_id,
        expected_session_id=acc.session_id,
        current_execution_status=acc.status,
    )
    if reconciliation is None:
        return False
    transcript_lane = _assistant_lane_from_transcript(
        reconciliation.canonical_turn_transcript
    )
    if transcript_lane:
        _apply_assistant_lane(
            acc, transcript_lane, journal_seq=envelope.seq, canonical=True
        )
    return True



def _mark_open_tools_interrupted(acc: _FoldAccumulator) -> None:
    if not acc.terminalized or acc.committed:
        return
    if acc.status not in {ExecutionStatus.INTERRUPTED, ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT}:
        return
    for tool_call_id in acc.tool_order:
        tool = acc.tools_by_id[tool_call_id]
        if tool.get("status") not in _TERMINAL_TOOL_STATUSES:
            tool["status"] = "interrupted"



def _derive_projection_state(
    acc: _FoldAccumulator,
    *,
    hitl_actionability: dict[str, Any] | None,
    hitl_residue: dict[str, Any] | None,
) -> str:
    if acc.gap is not None:
        return "recovering"
    if acc.committed:
        return "committed"
    if hitl_actionability or hitl_residue:
        return "hitl"
    if acc.terminalized:
        if acc.status == ExecutionStatus.FAILED:
            return "failed"
        if acc.status in {ExecutionStatus.INTERRUPTED, ExecutionStatus.TIMEOUT, "cancelled", "canceled"}:
            return "interrupted"
        return "finalizing"
    if acc.steering_lane:
        return "steering_applied"
    return "streaming"



def _derive_completeness(
    acc: _FoldAccumulator,
    *,
    pending_count: int,
    hitl_actionability: dict[str, Any] | None,
    hitl_residue: dict[str, Any] | None,
) -> str:
    if acc.gap is not None:
        return "ambiguous"
    has_renderable_lane = bool(acc.ordered_projection_keys)
    if has_renderable_lane or acc.committed:
        return "journal_reconstructed" if acc.journal_watermark > 0 else "complete"
    if hitl_actionability or hitl_residue:
        return "checkpoint_residue_only"
    if pending_count > 0 or acc.journal_watermark > 0:
        return "journal_reconstructed"
    return "status_only"



def _snapshot_updated_at(state: ExecutionState | Any, acc: _FoldAccumulator) -> str:
    candidates = [
        acc.latest_created_at,
        getattr(state, "updated_at", None),
        getattr(state, "created_at", None),
    ]
    for value in candidates:
        normalized = _datetime_to_iso(value)
        if normalized:
            return normalized
    return datetime.now(UTC).isoformat()



def _new_fold_accumulator(state: ExecutionState | Any) -> _FoldAccumulator:
    execution_id = _normalize_text(getattr(state, "execution_id", None))
    if not execution_id:
        raise LiveTurnReentryFoldError("ExecutionState.execution_id is required")
    return _FoldAccumulator(
        execution_id=execution_id,
        session_id=_normalize_text(getattr(state, "session_id", None)),
        ai_instance_id=_normalize_text(getattr(state, "ai_instance_id", None)),
        user_id=_normalize_text(getattr(state, "user_id", None)),
        turn_id=None,
        status=_normalize_status(getattr(state, "status", None)),
    )


def _apply_live_turn_reentry_evidence(
    acc: _FoldAccumulator,
    evidence: _RecoveredJournalEvidence,
) -> bool:
    envelope = evidence.envelope
    if envelope.seq is None:
        return True
    expected_seq = acc.journal_watermark + 1
    if envelope.seq != expected_seq:
        acc.gap = {"expected_seq": expected_seq, "observed_seq": envelope.seq}
        return False

    acc.journal_watermark = envelope.seq
    if envelope.created_at is not None:
        acc.latest_created_at = envelope.created_at

    event_type = envelope.event_type
    if not event_type or not is_semantic_durable_event_type(event_type):
        acc.ignored_event_count += 1
        return True
    if event_type == JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED:
        if not _apply_canonical_turn_projection_reconciliation(acc, envelope):
            acc.ignored_event_count += 1
        return True

    acc.session_id = acc.session_id or envelope.session_id
    acc.ai_instance_id = acc.ai_instance_id or envelope.ai_instance_id
    acc.user_id = acc.user_id or envelope.user_id
    acc.turn_id = acc.turn_id or envelope.turn_id
    if event_type in {"assistant_stream_progress", "partial_content"}:
        _apply_assistant_event(acc, envelope)
    elif event_type == JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE:
        if not _apply_assistant_text_piece_event(acc, envelope):
            acc.ignored_event_count += 1
    elif event_type in _TOOL_EVENT_TYPES:
        _apply_tool_event(acc, envelope)
    elif event_type == "worker_fact":
        _apply_worker_event(acc, envelope)
    elif event_type in {"parallel_group_start", "parallel_branch_terminal", "parallel_group_terminal"}:
        _apply_parallel_event(acc, envelope)
    elif event_type == "input_injection":
        _apply_steering_event(acc, evidence)
    elif event_type in {"execution_started", "execution_status_changed", "runtime_continuity_checkpoint"}:
        _apply_execution_progress(acc, envelope)
    elif event_type == _COMMITTED_EVENT_TYPE:
        if not _apply_committed_event(acc, evidence):
            acc.ignored_event_count += 1
    elif event_type in _TERMINAL_EVENT_TYPES:
        _apply_terminal_event(acc, envelope)
    else:
        acc.ignored_event_count += 1
    return True


def _terminal_canonical_history_binding(
    acc: _FoldAccumulator,
) -> dict[str, Any] | None:
    receipt = acc.terminal_transition_receipt
    if (
        not acc.committed
        or acc.terminal_validation_status != "valid"
        or receipt is None
    ):
        return None
    message_refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == TERMINAL_PROJECTION_PARTICIPANT_KIND
    ]
    if len(message_refs) != 1:
        return None
    return {
        "execution_id": receipt.execution_id,
        "session_id": receipt.session_id,
        "turn_id": receipt.turn_id,
        "transition_id": receipt.transition_id,
        "committed_seq": receipt.committed_seq,
        "message_id": message_refs[0].stable_id,
    }


def _finalize_live_turn_reentry_snapshot(
    *,
    state: ExecutionState | Any,
    acc: _FoldAccumulator,
    hitl_actionability: dict[str, Any] | None,
    hitl_residue: dict[str, Any] | None,
) -> LiveTurnReentrySnapshot:
    hitl_actionability = _canonical_hitl_actionability(hitl_actionability)
    if acc.status in _TERMINAL_EXECUTION_STATUSES and not acc.terminalized:
        acc.terminalized = True
    _mark_open_tools_interrupted(acc)

    pending_entries = extract_execution_pending_input_injections(getattr(state, "run_cache", None))
    pending_revision = extract_execution_pending_input_injection_revision(getattr(state, "run_cache", None))
    pending_input = {
        "count": len(pending_entries),
        "revision": pending_revision,
        "injections": clone_json_value(pending_entries),
    }
    hitl = {
        "actionability": clone_json_value(hitl_actionability),
        "residue": clone_json_value(hitl_residue),
    }
    projection_state = _derive_projection_state(
        acc,
        hitl_actionability=hitl_actionability,
        hitl_residue=hitl_residue,
    )
    completeness = _derive_completeness(
        acc,
        pending_count=len(pending_entries),
        hitl_actionability=hitl_actionability,
        hitl_residue=hitl_residue,
    )
    ordered_projection = [
        clone_json_value(acc.ordered_projection_by_key[key])
        for key in acc.ordered_projection_keys
        if key in acc.ordered_projection_by_key
    ]
    lanes = {
        "ordered": ordered_projection,
        "assistant": clone_json_value(acc.assistant_lane),
        "tools": [clone_json_value(acc.tools_by_id[key]) for key in acc.tool_order],
        "workers": [clone_json_value(acc.workers_by_id[key]) for key in acc.worker_order],
        "parallel": [clone_json_value(acc.parallel_by_group_id[key]) for key in acc.parallel_order],
        "steering": clone_json_value(acc.steering_lane),
        "execution_progress": clone_json_value(acc.execution_progress_lane),
    }
    if acc.closed_steering_turns:
        lanes["closed_steering_turns"] = clone_json_value(acc.closed_steering_turns)
    finality = {
        "terminal_observed": acc.terminalized,
        "durable_commit_observed": acc.committed,
        "terminal_event_type": acc.terminal_event_type,
        "terminal_status": acc.status if acc.terminalized else None,
        "terminal_reason": acc.terminal_reason,
        "durable_transition": clone_json_value(acc.committed_transition_cut),
        "durable_transition_validation": {
            "status": acc.terminal_validation_status,
            "reason": acc.terminal_validation_reason,
            "current_tail_seq": acc.terminal_validation_current_tail_seq,
        },
    }
    canonical_history_binding = _terminal_canonical_history_binding(acc)
    if canonical_history_binding is not None and acc.terminal_transition_receipt is not None:
        finality["durable_transition_receipt"] = transition_receipt_to_dict(
            acc.terminal_transition_receipt
        )
        finality["validation_status"] = "valid"
        finality["canonical_history_binding"] = canonical_history_binding
    return LiveTurnReentrySnapshot(
        execution_id=acc.execution_id,
        session_id=acc.session_id,
        turn_id=acc.turn_id,
        ai_instance_id=acc.ai_instance_id,
        user_id=acc.user_id,
        status=acc.status,
        projection_state=projection_state,
        journal_watermark=acc.journal_watermark,
        terminalized=acc.terminalized,
        committed=acc.committed,
        completeness=completeness,
        lanes=lanes,
        pending_input=pending_input,
        hitl=hitl,
        finality=finality,
        updated_at=_snapshot_updated_at(state, acc),
        gap=acc.gap,
        ignored_event_count=acc.ignored_event_count,
    )


def fold_live_turn_reentry_snapshot(
    *,
    state: ExecutionState | Any,
    events: Iterable[object],
    hitl_actionability: dict[str, Any] | None = None,
    hitl_residue: dict[str, Any] | None = None,
) -> LiveTurnReentrySnapshot:
    execution_id = _normalize_text(getattr(state, "execution_id", None))
    if not execution_id:
        raise LiveTurnReentryFoldError("ExecutionState.execution_id is required")

    acc = _new_fold_accumulator(state)
    evidence_rows = _normalize_journal_evidence(events, execution_id=execution_id)
    for evidence in evidence_rows:
        if not _apply_live_turn_reentry_evidence(acc, evidence):
            break
    return _finalize_live_turn_reentry_snapshot(
        state=state,
        acc=acc,
        hitl_actionability=hitl_actionability,
        hitl_residue=hitl_residue,
    )


async def _fresh_validate_terminal_transition(acc: _FoldAccumulator) -> None:
    receipt = acc.terminal_transition_receipt
    if receipt is None:
        if acc.committed_transition_cut is not None:
            acc.committed = False
            acc.committed_transition_cut = None
            acc.terminal_validation_status = "verification_required"
            acc.terminal_validation_reason = (
                "DB-loaded terminal evidence did not contain a complete canonical receipt identity"
            )
        return
    message_refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == TERMINAL_PROJECTION_PARTICIPANT_KIND
    ]
    if len(message_refs) != 1:
        acc.committed = False
        acc.committed_transition_cut = None
        acc.terminal_validation_status = "verification_required"
        acc.terminal_validation_reason = (
            "terminal receipt does not identify exactly one canonical projection participant"
        )
        return
    result = await validate_terminal_projection_receipt(
        receipt,
        unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
        participant_verifiers=terminal_projection_participant_verifiers(
            execution_id=receipt.execution_id,
            turn_id=receipt.turn_id,
            expected_status=(
                message_refs[0].expected_version_or_status or acc.status or "completed"
            ),
            expected_message_id=message_refs[0].stable_id,
        ),
    )
    acc.terminal_validation_status = result.status.value
    acc.terminal_validation_reason = result.reason
    acc.terminal_validation_current_tail_seq = result.current_tail_seq
    if result.accepted and result.receipt is not None:
        acc.terminal_transition_receipt = result.receipt
        acc.committed_transition_cut = transition_receipt_to_dict(result.receipt)
        acc.committed = True
        return
    acc.committed = False
    acc.committed_transition_cut = None


async def get_live_turn_reentry_journal_tail_seq(
    db: AsyncSession,
    *,
    execution_id: str,
) -> int:
    """Return the execution-scoped committed tail used to bound terminal drain."""
    return await crud_execution_event_journal.get_execution_event_max_seq(
        db,
        execution_id=execution_id,
    )


_DIRECT_DURABLE_TRANSITION_ALIAS_FIELDS = (
    "durable_transition_receipt",
    "validation_status",
    "journal_watermark",
    "canonical_history_binding",
)


def _scrub_direct_durable_transition_aliases(payload: dict[str, Any]) -> dict[str, Any]:
    projected = clone_json_value(payload)
    data = projected.get("data") if isinstance(projected, dict) else None
    if isinstance(data, dict):
        for field_name in _DIRECT_DURABLE_TRANSITION_ALIAS_FIELDS:
            data.pop(field_name, None)
    return projected


def _canonical_history_binding_from_receipt(
    receipt: DurableTransitionReceipt,
) -> dict[str, Any] | None:
    message_refs = [
        ref
        for ref in receipt.participant_refs
        if ref.kind == TERMINAL_PROJECTION_PARTICIPANT_KIND
    ]
    if len(message_refs) != 1:
        return None
    return {
        "execution_id": receipt.execution_id,
        "session_id": receipt.session_id,
        "turn_id": receipt.turn_id,
        "transition_id": receipt.transition_id,
        "committed_seq": receipt.committed_seq,
        "message_id": message_refs[0].stable_id,
    }


def _assert_recursion_hitl_wait_receipt_contract(
    receipt: DurableTransitionReceipt,
    *,
    source: Any,
) -> None:
    if (
        _normalize_text(source) != DEFAULT_DURABLE_TRANSITION_SOURCE
        or receipt.transition_kind != _HITL_TRANSITION_KIND
        or receipt.journal_event_type != _HITL_TRANSITION_KIND
        or receipt.semantic_kind != _HITL_TRANSITION_KIND
        or receipt.predecessor_seq != receipt.committed_seq - 1
        or not {"execution_state", _HITL_CHECKPOINT_PARTICIPANT_KIND}.issubset(
            _receipt_participant_kinds(receipt)
        )
    ):
        raise ValueError("Recursion HITL wait receipt does not match the canonical transition contract")


async def _project_live_turn_reentry_journal_row_payload(
    row: object,
    *,
    envelope: RecoveredExecutionEventEnvelope,
) -> dict[str, Any]:
    raw_payload = row.get("payload") if isinstance(row, Mapping) else getattr(row, "payload", None)
    public_payload = project_execution_journal_payload_for_public(
        event_type=envelope.event_type,
        payload=raw_payload if isinstance(raw_payload, dict) else envelope.payload,
    )
    projected = _scrub_direct_durable_transition_aliases(public_payload)
    data = projected.get("data") if isinstance(projected, dict) else None
    if not isinstance(data, dict):
        return projected

    if envelope.event_type == _COMMITTED_EVENT_TYPE:
        try:
            receipt = transition_receipt_from_committed_journal_row(row)
            _assert_terminal_transition_receipt_contract(receipt, source=envelope.source)
            history_binding = _canonical_history_binding_from_receipt(receipt)
            if history_binding is None:
                return projected
            message_ref = next(
                ref
                for ref in receipt.participant_refs
                if ref.kind == TERMINAL_PROJECTION_PARTICIPANT_KIND
            )
            validation = await validate_terminal_projection_receipt(
                receipt,
                unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
                participant_verifiers=terminal_projection_participant_verifiers(
                    execution_id=receipt.execution_id,
                    turn_id=receipt.turn_id,
                    expected_status=(
                        message_ref.expected_version_or_status
                        or _normalize_status(data.get("status"))
                        or "completed"
                    ),
                    expected_message_id=message_ref.stable_id,
                ),
            )
        except (StopIteration, TypeError, ValueError):
            return projected
        if (
            validation.accepted
            and validation.receipt == receipt
            and receipt.committed_seq == envelope.seq
        ):
            data["durable_transition_receipt"] = transition_receipt_to_dict(receipt)
            data["validation_status"] = validation.status.value
            data["journal_watermark"] = receipt.committed_seq
            data["canonical_history_binding"] = history_binding
        return projected

    if envelope.event_type == _HITL_TRANSITION_KIND:
        try:
            receipt = transition_receipt_from_committed_journal_row(row)
            _assert_recursion_hitl_wait_receipt_contract(receipt, source=envelope.source)
            validation = await validate_recursion_hitl_wait_receipt(
                receipt,
                unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
            )
        except (TypeError, ValueError):
            return projected
        current_tail_seq = validation.current_tail_seq
        if (
            validation.accepted
            and validation.receipt == receipt
            and isinstance(current_tail_seq, int)
            and current_tail_seq == receipt.committed_seq
            and receipt.committed_seq == envelope.seq
        ):
            data["durable_transition_receipt"] = transition_receipt_to_dict(receipt)
            data["validation_status"] = validation.status.value
            data["journal_watermark"] = current_tail_seq
    return projected


async def list_live_turn_reentry_journal_page(
    db: AsyncSession,
    *,
    execution_id: str,
    after_seq: int = 0,
    limit: int = DEFAULT_LIVE_TURN_REENTRY_PAGE_SIZE,
) -> list[LiveTurnReentryJournalDelta]:
    normalized_limit = min(max(int(limit), 1), MAX_LIVE_TURN_REENTRY_PAGE_SIZE)
    rows = await crud_execution_event_journal.list_execution_events(
        db,
        execution_id=execution_id,
        after_seq=after_seq if after_seq > 0 else None,
        limit=normalized_limit,
        tail_window=False,
    )
    deltas: list[LiveTurnReentryJournalDelta] = []
    for row in rows:
        envelope = RecoveredExecutionEventEnvelope.from_event(row)
        if envelope.seq is None:
            continue
        source = row.get("source") if isinstance(row, dict) else getattr(row, "source", None)
        deltas.append(
            LiveTurnReentryJournalDelta(
                execution_id=execution_id,
                seq=envelope.seq,
                event_type=envelope.event_type,
                source=_normalize_text(source),
                payload=await _project_live_turn_reentry_journal_row_payload(
                    row,
                    envelope=envelope,
                ),
                created_at=_datetime_to_iso(envelope.created_at),
            )
        )
    return deltas


async def load_live_turn_reentry_snapshot(
    db: AsyncSession,
    *,
    state: ExecutionState,
    page_size: int = DEFAULT_LIVE_TURN_REENTRY_PAGE_SIZE,
) -> LiveTurnReentrySnapshot:
    execution_id = _normalize_text(getattr(state, "execution_id", None))
    if not execution_id:
        raise LiveTurnReentryFoldError("ExecutionState.execution_id is required")
    normalized_page_size = min(max(int(page_size), 1), MAX_LIVE_TURN_REENTRY_PAGE_SIZE)
    acc = _new_fold_accumulator(state)
    hitl_actionability = await build_execution_live_hitl_actionability(db, state=state)
    pre_wait_assistant_lane = await _load_verified_hitl_pre_wait_assistant_lane(
        db,
        hitl_actionability=hitl_actionability,
    )
    if pre_wait_assistant_lane:
        _apply_assistant_lane(
            acc,
            clone_json_value(pre_wait_assistant_lane),
            journal_seq=None,
            canonical=True,
        )
    after_seq = 0
    while acc.gap is None:
        page = await crud_execution_event_journal.list_execution_events(
            db,
            execution_id=execution_id,
            after_seq=after_seq if after_seq > 0 else None,
            limit=normalized_page_size,
            tail_window=False,
        )
        if not page:
            break
        page_evidence = _normalize_journal_evidence(page, execution_id=execution_id)
        if not page_evidence:
            break
        for evidence in page_evidence:
            if not _apply_live_turn_reentry_evidence(acc, evidence):
                break
        next_after_seq = int(page_evidence[-1].envelope.seq or 0)
        if next_after_seq <= after_seq:
            raise LiveTurnReentryFoldError(
                f"journal pagination did not advance: execution_id={execution_id} after_seq={after_seq}"
            )
        after_seq = next_after_seq
        if len(page) < normalized_page_size:
            break

    await _fresh_validate_terminal_transition(acc)
    hitl_residue = await build_execution_hitl_residue(db, state=state)
    return _finalize_live_turn_reentry_snapshot(
        state=state,
        acc=acc,
        hitl_actionability=hitl_actionability,
        hitl_residue=hitl_residue,
    )


__all__ = [
    "DEFAULT_LIVE_TURN_REENTRY_PAGE_SIZE",
    "LIVE_TURN_REENTRY_CONTRACT_VERSION",
    "LIVE_TURN_REENTRY_SEQUENCE_SCOPE",
    "LIVE_TURN_REENTRY_VISIBLE_PAYLOAD_MAX_TEXT_LEN",
    "MAX_LIVE_TURN_REENTRY_PAGE_SIZE",
    "LiveTurnReentryFoldError",
    "LiveTurnReentryJournalDelta",
    "LiveTurnReentrySnapshot",
    "fold_live_turn_reentry_snapshot",
    "get_live_turn_reentry_journal_tail_seq",
    "list_live_turn_reentry_journal_page",
    "load_live_turn_reentry_snapshot",
]
