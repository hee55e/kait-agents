from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.final_synthesis_cursor import (
    FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
    validate_final_synthesis_input_cursor,
)
from kait_os_main.core.execution.semantic_durable_ledger import JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED
from kait_os_main.core.execution.input_injection_registry import (
    PendingInputProjectionReservation,
    ensure_execution_input_injection_id,
    release_execution_input_injection_projection,
)
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.durable_transition_barrier import (
    DURABLE_TRANSITION_DATA_FIELD,
    DurableParticipantRef,
    DurableTransitionConflict,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    DurableTransitionVerificationRequired,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    commit_transition,
    transition_receipt_from_committed_journal_row,
    transition_receipt_from_dict,
    transition_receipt_to_dict,
    validate_transition_receipt,
)
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.execution.pending_input_runtime_state import (
    normalize_pending_input_injection_snapshot,
)
from kait_os_main.services.execution.pending_input_runtime_sync import (
    sync_execution_pending_input_runtime_state,
)
from kait_os_main.utils.json_utils import clone_json_value

ACTOR_INPUT_COMMAND_TRANSITION_KIND = "actor_input_command"
ACTOR_INPUT_COMMAND_EVENT_TYPE = "actor_input_command_committed"
ACTOR_INPUT_COMMAND_SOURCE = "actor_input_command"
ACTOR_INPUT_COMMAND_EXECUTION_PARTICIPANT_KIND = "execution_state"
ACTOR_INPUT_COMMAND_ENVELOPE_SCHEMA_VERSION = 1
ACTOR_INPUT_COMMAND_ACTION = "append_pending_input"
PERSONAL_OWNER_STEERING_SOURCE = "execution_router_input_injection"
OWNER_VAULT_SAVE_STEERING_SOURCE = "owner_vault_save_steering"
_TERMINAL_FENCED_STEERING_SOURCES = (PERSONAL_OWNER_STEERING_SOURCE, OWNER_VAULT_SAVE_STEERING_SOURCE)
PERSONAL_STEERING_NOT_APPLIED_TERMINAL = "not_applied_terminal"
PERSONAL_STEERING_DISPOSITION_EVENT = "personal_steering_not_applied"
ACTOR_INPUT_COMMAND_RECOVERY_PAGE_SIZE = 250
ACTOR_INPUT_COMMAND_RECOVERY_MAX_EVENTS = 5000
_CONSUMED_INPUT_INJECTION_SOURCE = "execution_runner_input_injection_consumed"


@dataclass(frozen=True, slots=True)
class ActorInputCommand:
    spec: DurableTransitionSpec
    requirement: ReceiptRequirement
    payload: dict[str, Any]
    projection_source: str


@dataclass(frozen=True, slots=True)
class ValidatedActorInputCommand:
    receipt: DurableTransitionReceipt
    payload: dict[str, Any]
    projection_source: str


def _required_text(value: Any, *, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def _input_injection_identity(payload: Mapping[str, Any] | None) -> str:
    data = payload if isinstance(payload, Mapping) else {}
    metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
    return str(
        metadata.get("injection_id")
        or metadata.get("input_injection_id")
        or data.get("injection_id")
        or ""
    ).strip()


def _identity_digest(payload: Mapping[str, Any] | None) -> str:
    identity = _required_text(
        _input_injection_identity(payload),
        field_name="input_injection_id",
    )
    return sha256(identity.encode("utf-8")).hexdigest()


def consumed_input_injection_idempotency_key(payload: Mapping[str, Any] | None) -> str:
    return f"input_injection:{_identity_digest(payload)}"


def build_actor_input_command(
    *,
    execution_id: UUID | str,
    payload: dict[str, Any] | None,
    projection_source: str,
) -> ActorInputCommand:
    execution_id_text = _required_text(execution_id, field_name="execution_id")
    normalized_source = _required_text(projection_source, field_name="projection_source")
    candidate_payload = clone_json_value(payload) if isinstance(payload, Mapping) else {}
    ensure_execution_input_injection_id(candidate_payload)
    normalized_payload = normalize_pending_input_injection_snapshot(candidate_payload)
    if normalized_payload is None:
        raise ValueError("actor input command payload is empty")

    identity_digest = _identity_digest(normalized_payload)
    transition_data = {
        "command": ACTOR_INPUT_COMMAND_ACTION,
        "payload": clone_json_value(normalized_payload),
        "projection_source": normalized_source,
    }
    participant_ref = DurableParticipantRef(
        kind=ACTOR_INPUT_COMMAND_EXECUTION_PARTICIPANT_KIND,
        stable_id=execution_id_text,
        owner_scope=execution_id_text,
        expected_version_or_status=ExecutionStatus.RUNNING,
    )
    spec = DurableTransitionSpec(
        transition_kind=ACTOR_INPUT_COMMAND_TRANSITION_KIND,
        transition_id=f"actor_input_command:{identity_digest}",
        execution_id=execution_id_text,
        event_type=ACTOR_INPUT_COMMAND_EVENT_TYPE,
        idempotency_key=f"actor-input-command:{identity_digest}",
        data=transition_data,
        source=ACTOR_INPUT_COMMAND_SOURCE,
        participant_refs=(participant_ref,),
        process_generation=None,
        require_process_generation=False,
    )
    requirement = ReceiptRequirement(
        expected_transition_kind=ACTOR_INPUT_COMMAND_TRANSITION_KIND,
        expected_transition_data=transition_data,
        expected_execution_id=execution_id_text,
        freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
        required_participant_kinds=frozenset(
            {ACTOR_INPUT_COMMAND_EXECUTION_PARTICIPANT_KIND}
        ),
    )
    return ActorInputCommand(
        spec=spec,
        requirement=requirement,
        payload=normalized_payload,
        projection_source=normalized_source,
    )


def _build_actor_input_command_envelope(
    *,
    receipt: DurableTransitionReceipt,
    command: ActorInputCommand,
) -> dict[str, Any]:
    return {
        "schema_version": ACTOR_INPUT_COMMAND_ENVELOPE_SCHEMA_VERSION,
        "receipt": transition_receipt_to_dict(receipt),
        "payload": clone_json_value(command.payload),
        "projection_source": command.projection_source,
    }


def is_terminal_fenced_steering_source(source: str) -> bool:
    return source in _TERMINAL_FENCED_STEERING_SOURCES


class PersonalSteeringAfterTerminal(Exception):
    reason = PERSONAL_STEERING_NOT_APPLIED_TERMINAL


async def _admit_personal_steering_before_terminal(db: Any, spec: DurableTransitionSpec) -> None:
    # Use state-row -> journal lock order. T1 already reserves its marker under
    # this same transaction-local journal lock, before committing the response.
    # Check AFTER acquiring it: RUNNING alone is not proof of an open reply.
    from kait_os_main.services.execution.journal_writer import _acquire_execution_journal_sequence_lock

    state = (await db.execute(
        select(ExecutionState).where(ExecutionState.execution_id == spec.execution_id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    await _acquire_execution_journal_sequence_lock(db, execution_id=spec.execution_id)
    existing = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=spec.execution_id, idempotency_key=spec.idempotency_key,
    )
    if existing is not None:
        _, existing_command = _command_from_committed_row(existing)
        if existing_command.spec.data != spec.data:
            raise DurableTransitionConflict("personal steering identity already owns different content")
        # The normal DTT idempotent writer and fresh verification own replay.
        return
    terminal = await db.scalar(select(ExecutionEventJournal.seq).where(
        ExecutionEventJournal.execution_id == spec.execution_id,
        ExecutionEventJournal.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
    ).limit(1))
    if terminal is not None or state is None or state.status != ExecutionStatus.RUNNING:
        raise PersonalSteeringAfterTerminal()
    if spec.data.get("projection_source") == OWNER_VAULT_SAVE_STEERING_SOURCE:
        from kait_os_main.services.execution.owner_login_offer import authorize_save_notice_command

        if not await authorize_save_notice_command(db, state, spec.data.get("payload")):
            raise DurableTransitionConflict("vault save notice has no current exact Owner receipt")


def personal_steering_disposition_key(consumed_key: str) -> str:
    return "personal-steering-not-applied:" + consumed_key.removeprefix("input_injection:")


async def settle_personal_steering_at_terminal(db: Any, spec: DurableTransitionSpec) -> None:
    """Persist steering dispositions outside the final answer's input cut with T1."""
    from kait_os_main.services.execution.journal_writer import (
        _acquire_execution_journal_sequence_lock,
        append_execution_event,
    )

    await _acquire_execution_journal_sequence_lock(db, execution_id=spec.execution_id)
    rows = ExecutionEventJournal
    existing_terminal = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=spec.execution_id, idempotency_key=spec.idempotency_key,
    )
    if existing_terminal is not None:
        return  # Never retrofit a historical terminal receipt on retry.

    raw_cursor = spec.data.get(FINAL_SYNTHESIS_INPUT_CURSOR_KEY)
    answer_cut = (
        validate_final_synthesis_input_cursor(raw_cursor, expected_execution_id=spec.execution_id)["journal_seq"]
        if raw_cursor is not None else None
    )
    result = await db.scalars(select(rows).where(
        rows.execution_id == spec.execution_id,
        rows.event_type == ACTOR_INPUT_COMMAND_EVENT_TYPE,
        rows.source == ACTOR_INPUT_COMMAND_SOURCE,
        rows.payload["data"]["projection_source"].as_string().in_(_TERMINAL_FENCED_STEERING_SOURCES),
    ).order_by(rows.seq))
    for command_row in result:
        _, command = _command_from_committed_row(command_row)
        if (
            str(command_row.user_id) != spec.user_id
            or str(command_row.session_id) != spec.session_id
            or str(command_row.ai_instance_id) != spec.ai_instance_id
        ):
            raise DurableTransitionConflict("personal steering command scope differs from terminal projection")
        consumed_key = consumed_input_injection_idempotency_key(command.payload)
        consumed = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db, execution_id=spec.execution_id, idempotency_key=consumed_key,
        )
        if consumed is not None:
            _require_consumed_input_event(consumed)
            if consumed.seq <= command_row.seq or any(
                getattr(consumed, attr) != getattr(command_row, attr)
                for attr in ("execution_id", "user_id", "session_id", "ai_instance_id")
            ):
                raise DurableTransitionVerificationRequired("personal steering consumption does not bind to command")
            # Without a frozen cut we have delivery evidence, not evidence of exclusion.
            if answer_cut is None or consumed.seq <= answer_cut:
                continue
        await append_execution_event(
            db, execution_id=spec.execution_id, user_id=spec.user_id,
            session_id=spec.session_id, ai_instance_id=spec.ai_instance_id, turn_id=spec.turn_id,
            event_type=PERSONAL_STEERING_DISPOSITION_EVENT, source=PERSONAL_STEERING_DISPOSITION_EVENT,
            idempotency_key=personal_steering_disposition_key(consumed_key),
            data={"command_idempotency_key": command_row.idempotency_key,
                  "command_seq": command_row.seq, "terminal_idempotency_key": spec.idempotency_key},
        )

async def commit_actor_input_command(
    *,
    execution_id: UUID | str,
    payload: dict[str, Any] | None,
    projection_source: str,
    unit_of_work: Any | None = None,
) -> dict[str, Any]:
    command = build_actor_input_command(
        execution_id=execution_id,
        payload=payload,
        projection_source=projection_source,
    )
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    if command.projection_source in _TERMINAL_FENCED_STEERING_SOURCES:
        receipt = await commit_transition(
            command.spec, unit_of_work=uow,
            pre_journal_participants=(_admit_personal_steering_before_terminal,),
        )
    else:
        receipt = await commit_transition(command.spec, unit_of_work=uow)
    validation = await validate_transition_receipt(
        receipt,
        requirement=command.requirement,
        unit_of_work=uow,
    )
    if not validation.accepted or validation.receipt is None:
        raise DurableTransitionVerificationRequired(
            f"actor input command could not be freshly validated: {validation.reason}"
        )
    if (command.projection_source in _TERMINAL_FENCED_STEERING_SOURCES
        and await personal_steering_was_not_applied(command.spec.execution_id, command.payload, uow)
    ):
        raise PersonalSteeringAfterTerminal()
    return _build_actor_input_command_envelope(
        receipt=validation.receipt,
        command=command,
    )


def _parse_actor_input_command_envelope(
    envelope: Mapping[str, Any] | None,
) -> tuple[DurableTransitionReceipt, ActorInputCommand]:
    data = envelope if isinstance(envelope, Mapping) else {}
    if data.get("schema_version") != ACTOR_INPUT_COMMAND_ENVELOPE_SCHEMA_VERSION:
        raise ValueError("unsupported actor input command envelope schema version")
    raw_receipt = data.get("receipt")
    if not isinstance(raw_receipt, Mapping):
        raise ValueError("actor input command envelope is missing its receipt")
    raw_payload = data.get("payload")
    if not isinstance(raw_payload, Mapping):
        raise ValueError("actor input command envelope is missing its payload")
    projection_source = _required_text(
        data.get("projection_source"),
        field_name="projection_source",
    )
    receipt = transition_receipt_from_dict(raw_receipt)
    command = build_actor_input_command(
        execution_id=receipt.execution_id,
        payload=dict(raw_payload),
        projection_source=projection_source,
    )
    expected_receipt_identity = (
        command.spec.transition_kind,
        command.spec.transition_id,
        command.spec.idempotency_key,
        str(command.spec.execution_id),
        command.spec.event_type,
    )
    actual_receipt_identity = (
        receipt.transition_kind,
        receipt.transition_id,
        receipt.idempotency_key,
        receipt.execution_id,
        receipt.journal_event_type,
    )
    if actual_receipt_identity != expected_receipt_identity:
        raise DurableTransitionVerificationRequired(
            "actor input command receipt identity does not match its payload"
        )
    # Early actor-input command rows were accidentally stamped with the active
    # worker generation even though their transition spec is generation-unbound.
    # The receipt is still reread and verified against the durable journal below,
    # so tolerate that legacy marker to keep already-committed input recoverable.
    # New commits remain unbound because build_actor_input_command() explicitly
    # opts out and the durable transition barrier now preserves that choice.
    return receipt, command


async def validate_actor_input_command_envelope(
    *,
    execution_id: UUID | str,
    envelope: Mapping[str, Any] | None,
    unit_of_work: Any | None = None,
) -> ValidatedActorInputCommand:
    receipt, command = _parse_actor_input_command_envelope(envelope)
    execution_id_text = _required_text(execution_id, field_name="execution_id")
    if receipt.execution_id != execution_id_text:
        raise DurableTransitionVerificationRequired(
            "actor input command envelope belongs to another execution"
        )
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    validation = await validate_transition_receipt(
        receipt,
        requirement=command.requirement,
        unit_of_work=uow,
    )
    if not validation.accepted or validation.receipt is None:
        raise DurableTransitionVerificationRequired(
            f"actor input command receipt validation failed: {validation.reason}"
        )
    return ValidatedActorInputCommand(
        receipt=validation.receipt,
        payload=clone_json_value(command.payload),
        projection_source=command.projection_source,
    )


async def _is_consumed_actor_input_command(
    *,
    execution_id: str,
    payload: Mapping[str, Any],
    unit_of_work: Any,
) -> bool:
    consumed_key = consumed_input_injection_idempotency_key(payload)
    async with unit_of_work.open("execution.actor_input_command.consumed_check") as db:
        return await has_actor_input_consumption(db, execution_id, consumed_key)


async def has_actor_input_consumption(db: Any, execution_id: str, consumed_key: str) -> bool:
    row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=execution_id, idempotency_key=consumed_key,
    )
    if row is None:
        return False
    _require_consumed_input_event(row)
    return True


def _require_consumed_input_event(row: Any) -> None:
    if str(getattr(row, "event_type", "") or "").strip() != EventType.INPUT_INJECTION.value:
        raise DurableTransitionVerificationRequired(
            "actor input consumed identity belongs to another journal event kind"
        )
    if str(getattr(row, "source", "") or "").strip() != _CONSUMED_INPUT_INJECTION_SOURCE:
        raise DurableTransitionVerificationRequired(
            "actor input consumed identity belongs to another journal source"
        )


async def personal_steering_was_not_applied(
    execution_id: str, payload: Mapping[str, Any], unit_of_work: Any | None = None,
) -> bool:
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    consumed_key = consumed_input_injection_idempotency_key(payload)
    async with uow.open("execution.actor_input_command.terminal_disposition") as db:
        return await has_personal_steering_terminal_disposition(db, execution_id, consumed_key)


async def has_personal_steering_terminal_disposition(
    db: Any, execution_id: str, consumed_key: str,
) -> bool:
    row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=execution_id, idempotency_key=personal_steering_disposition_key(consumed_key),
    )
    if row is None:
        return False
    await _read_personal_steering_disposition_links(db, row)
    return True


def _journal_data(row: ExecutionEventJournal) -> Mapping[str, Any]:
    data = row.payload.get("data") if isinstance(row.payload, Mapping) else None
    return data if isinstance(data, Mapping) else {}


async def _read_personal_steering_disposition_links(
    db: Any, row: ExecutionEventJournal,
) -> tuple[ActorInputCommand, ExecutionEventJournal]:
    from kait_os_main.services.execution.terminal_transition_barrier import TERMINAL_PROJECTION_SOURCE

    if row.event_type != PERSONAL_STEERING_DISPOSITION_EVENT or row.source != PERSONAL_STEERING_DISPOSITION_EVENT:
        raise DurableTransitionVerificationRequired("personal steering disposition key has a foreign journal owner")
    data = _journal_data(row)
    command_key, terminal_key = data.get("command_idempotency_key"), data.get("terminal_idempotency_key")
    if not isinstance(command_key, str) or not isinstance(terminal_key, str):
        raise DurableTransitionVerificationRequired("personal steering disposition links are missing")
    command_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=row.execution_id, idempotency_key=command_key,
    )
    terminal = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=row.execution_id, idempotency_key=terminal_key,
    )
    if (
        command_row is None or terminal is None
        or command_row.event_type != ACTOR_INPUT_COMMAND_EVENT_TYPE or command_row.source != ACTOR_INPUT_COMMAND_SOURCE
        or terminal.event_type != JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED or terminal.source != TERMINAL_PROJECTION_SOURCE
        or not command_row.seq == data.get("command_seq") < row.seq < terminal.seq
        or terminal.turn_id != row.turn_id
        or any(getattr(command_row, key) != getattr(row, key) or getattr(terminal, key) != getattr(row, key)
               for key in ("execution_id", "user_id", "session_id", "ai_instance_id"))
    ):
        raise DurableTransitionVerificationRequired("personal steering disposition links are inconsistent")
    _, command = _command_from_committed_row(command_row)
    if (
        command.projection_source not in _TERMINAL_FENCED_STEERING_SOURCES
        or command.spec.idempotency_key != command_key
        or row.idempotency_key != personal_steering_disposition_key(consumed_input_injection_idempotency_key(command.payload))
    ):
        raise DurableTransitionVerificationRequired("personal steering disposition command identity mismatch")
    return command, terminal


async def read_personal_steering_history_annotations(
    db: Any, *, user_id: UUID, session_id: UUID, assistant_message_ids: set[UUID],
) -> dict[UUID, list[dict[str, str]]]:
    """Read display-only annotations anchored to the authorized history window."""
    if not assistant_message_ids:
        return {}
    from sqlalchemy.orm import aliased
    from kait_os_main.services.execution.terminal_transition_barrier import TERMINAL_PROJECTION_SOURCE

    row = ExecutionEventJournal
    terminal = aliased(row)
    result = await db.scalars(select(row).join(terminal, (
        (terminal.execution_id == row.execution_id)
        & (terminal.idempotency_key == row.payload["data"]["terminal_idempotency_key"].as_string())
    )).where(
        row.user_id == user_id, row.session_id == session_id,
        row.event_type == PERSONAL_STEERING_DISPOSITION_EVENT, row.source == PERSONAL_STEERING_DISPOSITION_EVENT,
        terminal.user_id == user_id, terminal.session_id == session_id,
        terminal.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
        terminal.source == TERMINAL_PROJECTION_SOURCE,
        terminal.payload["data"]["message_id"].as_string().in_(sorted(map(str, assistant_message_ids))),
    ).order_by(row.execution_id, row.seq))
    annotations: dict[UUID, list[dict[str, str]]] = {}
    for disposition in result:
        command, marker = await _read_personal_steering_disposition_links(db, disposition)
        if command.projection_source != PERSONAL_OWNER_STEERING_SOURCE:
            continue  # A vault receipt is an Owner action, not a chat message they typed.
        message_id = UUID(str(_journal_data(marker)["message_id"]))
        text = extract_text(command.payload.get("user_message"))
        annotations.setdefault(message_id, []).append({
            "input_injection_id": _input_injection_identity(command.payload),
            "text": text,
            "state": PERSONAL_STEERING_NOT_APPLIED_TERMINAL,
        })
    return annotations
async def read_personal_steering_retry(
    *, db: Any, state: ExecutionState, owner_user_id: UUID | str, payload: dict[str, Any],
    unit_of_work: Any | None = None,
) -> str | None:
    """Resolve a known exact attempt without admitting or dispatching new work."""
    if not _input_injection_identity(payload):
        return None
    if str(state.user_id) != str(owner_user_id):
        raise DurableTransitionVerificationRequired("personal steering owner changed")
    command = build_actor_input_command(
        execution_id=state.execution_id, payload=payload, projection_source=PERSONAL_OWNER_STEERING_SOURCE,
    )
    row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=command.spec.execution_id, idempotency_key=command.spec.idempotency_key,
    )
    if row is None:
        return None
    receipt, committed = _command_from_committed_row(row)
    if committed.spec.data != command.spec.data:
        raise DurableTransitionConflict("personal steering identity already owns different content")
    requirement = replace(
        command.requirement, expected_user_id=str(owner_user_id), expected_session_id=str(state.session_id),
        expected_ai_instance_id=str(state.ai_instance_id), allow_execution_state_status_drift=True,
    )
    validation = await validate_transition_receipt(
        receipt, requirement=requirement, unit_of_work=unit_of_work or SQLAlchemyOrchestrationUnitOfWork(),
    )
    if not validation.accepted:
        raise DurableTransitionVerificationRequired("personal steering retry receipt is not verified")
    consumed_key = consumed_input_injection_idempotency_key(command.payload)
    if await has_personal_steering_terminal_disposition(db, command.spec.execution_id, consumed_key):
        return PERSONAL_STEERING_NOT_APPLIED_TERMINAL
    consumed = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db, execution_id=command.spec.execution_id, idempotency_key=consumed_key,
    )
    if consumed is not None:
        _require_consumed_input_event(consumed)
        if (consumed.seq <= row.seq or any(
            getattr(consumed, field) != getattr(row, field) for field in ('user_id', 'session_id', 'ai_instance_id')
        )):
            raise DurableTransitionVerificationRequired("personal steering consumption scope mismatch")
        return "already_consumed"
    return "verification_required"  # A known attempt must never become an automatic new turn.

async def project_actor_input_command_envelope(
    execution_id: UUID | str,
    envelope: Mapping[str, Any] | None,
    *,
    local_preparation: PendingInputProjectionReservation | None = None,
    unit_of_work: Any | None = None,
) -> int:
    execution_id_text = _required_text(execution_id, field_name="execution_id")
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    try:
        validated = await validate_actor_input_command_envelope(
            execution_id=execution_id_text,
            envelope=envelope,
            unit_of_work=uow,
        )
        if (validated.projection_source in _TERMINAL_FENCED_STEERING_SOURCES
            and await personal_steering_was_not_applied(execution_id_text, validated.payload, uow)
        ) or await _is_consumed_actor_input_command(
            execution_id=execution_id_text,
            payload=validated.payload,
            unit_of_work=uow,
        ):
            release_execution_input_injection_projection(
                execution_id_text,
                local_preparation,
            )
            return 0
        return await sync_execution_pending_input_runtime_state(
            execution_id_text,
            validated.payload,
            source=validated.projection_source,
            local_preparation=local_preparation,
        )
    except BaseException:
        release_execution_input_injection_projection(
            execution_id_text,
            local_preparation,
        )
        raise


def _command_from_committed_row(row: Any) -> tuple[DurableTransitionReceipt, ActorInputCommand]:
    if str(getattr(row, "event_type", "") or "").strip() != ACTOR_INPUT_COMMAND_EVENT_TYPE:
        raise ValueError("journal row is not an actor input command")
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, Mapping):
        raise ValueError("actor input command journal row has no data")
    command_payload = data.get("payload")
    if not isinstance(command_payload, Mapping):
        raise ValueError("actor input command journal row has no payload")
    projection_source = _required_text(
        data.get("projection_source"),
        field_name="projection_source",
    )
    receipt = transition_receipt_from_committed_journal_row(row)
    command = build_actor_input_command(
        execution_id=receipt.execution_id,
        payload=dict(command_payload),
        projection_source=projection_source,
    )
    return receipt, command


async def load_actor_input_command_envelope_from_journal_signal(
    signal_data: Mapping[str, Any] | None,
    *,
    unit_of_work: Any | None = None,
) -> dict[str, Any]:
    data = signal_data if isinstance(signal_data, Mapping) else {}
    if str(data.get("event_type") or "").strip() != ACTOR_INPUT_COMMAND_EVENT_TYPE:
        raise ValueError("journal signal is not an actor input command")
    execution_id = _required_text(data.get("execution_id"), field_name="execution_id")
    payload = data.get("payload") if isinstance(data.get("payload"), Mapping) else {}
    payload_data = payload.get("data") if isinstance(payload.get("data"), Mapping) else {}
    marker = (
        payload_data.get(DURABLE_TRANSITION_DATA_FIELD)
        if isinstance(payload_data.get(DURABLE_TRANSITION_DATA_FIELD), Mapping)
        else {}
    )
    idempotency_key = _required_text(
        data.get("idempotency_key") or marker.get("idempotency_key"),
        field_name="idempotency_key",
    )
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    async with uow.open("execution.actor_input_command.live_reread") as db:
        row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db,
            execution_id=execution_id,
            idempotency_key=idempotency_key,
        )
    if row is None:
        raise DurableTransitionVerificationRequired(
            "actor input command journal signal has no committed row"
        )
    receipt, command = _command_from_committed_row(row)
    return _build_actor_input_command_envelope(receipt=receipt, command=command)


async def list_committed_actor_input_command_envelopes(
    *,
    execution_id: UUID | str,
    unit_of_work: Any | None = None,
    max_events: int = ACTOR_INPUT_COMMAND_RECOVERY_MAX_EVENTS,
) -> list[dict[str, Any]]:
    execution_id_text = _required_text(execution_id, field_name="execution_id")
    normalized_max = max(1, int(max_events))
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    envelopes: list[dict[str, Any]] = []
    cursor = 0
    scanned = 0
    while scanned < normalized_max:
        page_limit = min(ACTOR_INPUT_COMMAND_RECOVERY_PAGE_SIZE, normalized_max - scanned)
        async with uow.open("execution.actor_input_command.catch_up") as db:
            result = await db.execute(
                select(ExecutionEventJournal)
                .where(
                    ExecutionEventJournal.execution_id == execution_id_text,
                    ExecutionEventJournal.event_type == ACTOR_INPUT_COMMAND_EVENT_TYPE,
                    ExecutionEventJournal.seq > cursor,
                )
                .order_by(ExecutionEventJournal.seq.asc())
                .limit(page_limit)
            )
            rows = list(result.scalars().all())
        if not rows:
            return envelopes
        for row in rows:
            receipt, command = _command_from_committed_row(row)
            envelopes.append(
                _build_actor_input_command_envelope(receipt=receipt, command=command)
            )
            cursor = max(cursor, int(getattr(row, "seq", 0) or 0))
        scanned += len(rows)
        if len(rows) < page_limit:
            return envelopes
    raise DurableTransitionVerificationRequired(
        "actor input command recovery exceeded its bounded journal scan"
    )


async def recover_committed_actor_input_commands(
    *,
    execution_id: UUID | str,
    unit_of_work: Any | None = None,
) -> int:
    projected = 0
    for envelope in await list_committed_actor_input_command_envelopes(
        execution_id=execution_id,
        unit_of_work=unit_of_work,
    ):
        pending_count = await project_actor_input_command_envelope(
            execution_id,
            envelope,
            unit_of_work=unit_of_work,
        )
        if pending_count > 0:
            projected += 1
    return projected


__all__ = [
    "ACTOR_INPUT_COMMAND_ACTION",
    "ACTOR_INPUT_COMMAND_ENVELOPE_SCHEMA_VERSION",
    "ACTOR_INPUT_COMMAND_EVENT_TYPE",
    "ACTOR_INPUT_COMMAND_SOURCE",
    "ACTOR_INPUT_COMMAND_TRANSITION_KIND",
    "ActorInputCommand",
    "ValidatedActorInputCommand",
    "build_actor_input_command",
    "commit_actor_input_command",
    "consumed_input_injection_idempotency_key",
    "list_committed_actor_input_command_envelopes",
    "load_actor_input_command_envelope_from_journal_signal",
    "project_actor_input_command_envelope",
    "recover_committed_actor_input_commands",
    "validate_actor_input_command_envelope",
]
