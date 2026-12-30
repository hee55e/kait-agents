"""Kind-neutral park evidence ingress (M2).

One function commits the fact that a park's evidence producer reported an
outcome, and admits exactly one successor. It generalizes the browser-auth
verifier ingress: the *sequence* (evidence -> successor -> link -> continuation
admission -> exact publication claim) and its invariants are owned here, while
every name written to the journal comes from the kind's vocabulary so that
already-parked executions stay readable.

Why the names are kind-owned: recovery and validation look journal rows up by
exact event name and idempotency key. Renaming them during a refactor would
strand every execution parked by the previous release.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import select

from kait_os_main.core.execution.park_wait import (
    PARK_VERDICTS,
    ParkKind,
    ParkVerificationRequired,
    ParkWait,
    ParkWaitResume,
    get_park_kind,
    registered_park_kinds,
    validate_park_verdict,
    validate_park_wait,
)
from kait_os_main.crud.execution.crud_execution_event_journal import get_execution_event_by_idempotency_key
from kait_os_main.crud.execution.crud_execution_state import create_execution_state
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import (
    ExecutionRecoveryDisposition,
    ExecutionState,
    ExecutionStatus,
)
from kait_os_main.services.execution.execution_lease import lock_execution_state_for_owned_lease
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.execution.process_identity import (
    build_execution_process_identity,
    get_bound_execution_process_identity,
)
from kait_os_main.services.execution.restart_recovery_classification import (
    EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    tool_barrier_identity,
)
from kait_os_main.services.execution.session_continuation_admission import (
    ADMISSION_STATE_DEFERRED,
    ADMISSION_STATE_RUNNABLE,
    admit_session_continuation,
    lock_session_continuation_scope,
    mark_session_continuation_candidate,
    publish_session_continuation_exact_claim,
)
from kait_os_main.services.execution.session_runnable_slot import (
    get_bound_session_runnable_slot_receipt,
    release_session_runnable_slot,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    TOOL_CLIENT_EVENT_TYPE,
    TOOL_TERMINAL_EVENT_TYPES,
    client_tool_event_is_terminal,
    shell_background_terminal_settlements,
    tool_terminal_event_is_semantically_settled,
)


def _scope(row) -> tuple:
    return tuple(str(value or "") for value in (row.user_id, row.session_id, row.ai_instance_id))


def _parked(state) -> bool:
    return (
        getattr(state, "status", None) == ExecutionStatus.INTERRUPTED
        and getattr(state, "recovery_disposition", None) == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
        and all(_scope(state))
    )


def _matches_data(row: ExecutionEventJournal, expected: dict) -> bool:
    data = row.payload.get("data") if isinstance(row.payload, dict) else None
    # The journal writer may add execution/turn fields; no producer extras cross.
    return isinstance(data, dict) and all(
        key not in data or data[key] == str(getattr(row, key)) for key in ("execution_id", "turn_id")
    ) and {
        key: value for key, value in data.items() if key not in {"execution_id", "turn_id"}
    } == expected and all(type(data[key]) is type(value) for key, value in expected.items())


async def _stopped(db, *execution_ids) -> bool:
    journal = ExecutionEventJournal
    return await db.scalar(select(journal.seq).where(
        journal.execution_id.in_(execution_ids),
        journal.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    ).limit(1)) is not None


async def _latest_wait(db, execution_id: UUID, kind: ParkKind):
    return await db.scalar(select(ExecutionEventJournal).where(
        ExecutionEventJournal.execution_id == execution_id,
        ExecutionEventJournal.event_type == kind.vocabulary.wait_event,
    ).order_by(ExecutionEventJournal.seq.desc()).limit(1))


async def _prompt_closed(db, wait_row, kind: ParkKind) -> bool:
    journal = ExecutionEventJournal
    stopped = await db.scalar(select(journal.seq).where(
        journal.execution_id == wait_row.execution_id,
        journal.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    ).limit(1))
    if stopped is not None:
        return True
    later_outcome = await db.scalar(select(journal.seq).where(
        journal.execution_id == wait_row.execution_id,
        journal.seq > wait_row.seq,
        journal.event_type.in_((kind.vocabulary.evidence_event, kind.vocabulary.consumed_event)),
    ).limit(1))
    return later_outcome is not None


async def _current_wait(db, source, wait: ParkWait, turn_id: str, kind: ParkKind):
    vocab = kind.vocabulary
    row = await _latest_wait(db, source.execution_id, kind)
    if (row is None or row.source != vocab.wait_source or row.turn_id != turn_id
            or _scope(row) != _scope(source) or not _matches_data(row, kind.journal_binding(wait))
            or row.idempotency_key != f"{vocab.idempotency_prefix}:wait:{wait.wait_id}"
            or await _stopped(db, source.execution_id)):
        raise ParkVerificationRequired("park wait does not match the current source")
    return row


async def _load_checkpoint(db, source, wait: ParkWait, wait_row, kind: ParkKind):
    vocab = kind.vocabulary
    row = await get_execution_event_by_idempotency_key(
        db, execution_id=source.execution_id,
        idempotency_key=f"{vocab.idempotency_prefix}:checkpoint:{wait.wait_id}",
    )
    if (row is None or row.source != vocab.wait_source or row.event_type != vocab.checkpoint_event
            or row.seq + 1 != wait_row.seq or row.turn_id != wait_row.turn_id or _scope(row) != _scope(source)):
        raise ParkVerificationRequired("park checkpoint is not the admitted wait prefix")
    transcript = row.payload.get("data", {}).get("pre_wait_transcript")
    kind.require_transcript(wait, transcript)
    if not _matches_data(row, {"wait_id": str(wait.wait_id), "pre_wait_transcript": transcript}):
        raise ParkVerificationRequired("park checkpoint payload mismatch")
    return transcript


async def _assert_exact_tool_cut(db, source, wait: ParkWait, turn_id: str, park_kind: ParkKind) -> None:
    """Require exactly one unresolved tool occurrence, and that it is this park's."""
    journal = ExecutionEventJournal
    rows = list((await db.scalars(select(journal).where(
        journal.execution_id == source.execution_id,
    ).order_by(journal.seq).limit(5001))).all())
    if len(rows) > 5000 or any(row.seq != i or _scope(row) != _scope(source) for i, row in enumerate(rows, 1)):
        raise ParkVerificationRequired("park journal cut is incomplete")
    shell = shell_background_terminal_settlements(rows)
    unresolved = set()
    target = f"call:{wait.tool_call_id}"
    exact_intent = False
    for row in rows:
        event_kind = row.event_type
        if event_kind == "shell_background_task" and row.seq in shell:
            unresolved.discard(shell[row.seq])
        if event_kind not in TOOL_TERMINAL_EVENT_TYPES | {"tool_call", "tool_call_start", TOOL_CLIENT_EVENT_TYPE}:
            continue
        data = row.payload.get("data") or {}
        identity = tool_barrier_identity(data)
        if not identity:
            raise ParkVerificationRequired("park has an unbound tool barrier")
        if event_kind in {"tool_call", "tool_call_start"} and identity == target:
            args = data.get("tool_args", data.get("arguments"))
            if (row.turn_id != turn_id or data.get("tool_name") != park_kind.vocabulary.tool_name
                    or not park_kind.matches_occurrence(wait, args)):
                raise ParkVerificationRequired("park occurrence disagrees with journal intent")
            exact_intent = True
        settled = (event_kind in TOOL_TERMINAL_EVENT_TYPES and (
            shell.get(row.seq) == identity or tool_terminal_event_is_semantically_settled(event_kind, data)
        )) or (event_kind == TOOL_CLIENT_EVENT_TYPE and client_tool_event_is_terminal(data))
        if settled:
            if identity == target:
                raise ParkVerificationRequired("park occurrence already has a result")
            unresolved.discard(identity)
        else:
            unresolved.add(identity)
    if not exact_intent or unresolved != {target}:
        raise ParkVerificationRequired("park requires exactly one unresolved occurrence")


def _link_ids(wait: ParkWait, kind: ParkKind) -> tuple[UUID, UUID]:
    vocab = kind.vocabulary
    return uuid5(wait.wait_id, vocab.evidence_namespace), uuid5(wait.wait_id, vocab.successor_namespace)


def _evidence_data(wait: ParkWait, wait_row, evidence_id: UUID, kind: ParkKind,
                   verdict: str, evidence: Mapping | None) -> dict:
    data = {
        **kind.journal_binding(wait),
        "wait_seq": wait_row.seq,
        "evidence_id": str(evidence_id),
        "outcome": verdict,
    }
    if evidence:
        data["evidence"] = dict(evidence)
    return data


def _link_data(wait: ParkWait, wait_row, evidence_row, kind: ParkKind) -> dict:
    return {
        "wait_seq": wait_row.seq,
        "evidence_seq": evidence_row.seq,
        "successor_execution_id": str(_link_ids(wait, kind)[1]),
    }


def _locator(wait: ParkWait, evidence_id: UUID, turn_id: str) -> dict:
    return {
        "source_execution_id": str(wait.source_execution_id),
        "wait_id": str(wait.wait_id),
        "evidence_id": str(evidence_id),
        "source_turn_id": turn_id,
    }


async def load_park_link(db, *, source, successor, turn_id: str, wait: ParkWait, kind: ParkKind) -> UUID:
    """Validate the atomic evidence/link pair against journal facts."""
    vocab = kind.vocabulary
    if (source is None or source.status != ExecutionStatus.INTERRUPTED
            or source.recovery_disposition != ExecutionRecoveryDisposition.CONTINUATION_CREATED
            or successor.recovery_source_execution_id != source.execution_id
            or _scope(source) != _scope(successor)):
        raise ParkVerificationRequired("park source/successor relationship is not committed")
    wait_row = await _latest_wait(db, source.execution_id, kind)
    if wait_row is None:
        raise ParkVerificationRequired("park source wait is missing")
    await _current_wait(db, source, wait, turn_id, kind)
    evidence_id, successor_id = _link_ids(wait, kind)
    evidence = await get_execution_event_by_idempotency_key(
        db, execution_id=source.execution_id,
        idempotency_key=f"{vocab.idempotency_prefix}:evidence:{evidence_id}",
    )
    link = await get_execution_event_by_idempotency_key(
        db, execution_id=source.execution_id,
        idempotency_key=f"{vocab.idempotency_prefix}:successor:{wait.wait_id}",
    )
    latest = await db.scalar(select(ExecutionEventJournal.seq).where(
        ExecutionEventJournal.execution_id == source.execution_id,
        ExecutionEventJournal.event_type == vocab.evidence_event,
    ).order_by(ExecutionEventJournal.seq.desc()).limit(1))
    if evidence is None or link is None:
        raise ParkVerificationRequired("park evidence/link rows are missing")
    # The verdict is not known to a re-reading caller, so it is taken from the
    # committed row and then re-validated as a legal verdict; every other field
    # is compared strictly.
    committed = (evidence.payload.get("data") or {}).get("outcome")
    if committed not in PARK_VERDICTS:
        raise ParkVerificationRequired("park evidence carries an illegal verdict")
    evidence_payload = (evidence.payload.get("data") or {}).get("evidence")
    if (evidence.seq != latest or evidence.seq <= wait_row.seq
            or link.seq != evidence.seq + 1 or evidence.source != vocab.evidence_source
            or evidence.event_type != vocab.evidence_event or link.source != vocab.wait_source
            or link.event_type != vocab.link_event
            or any(row.turn_id != turn_id or _scope(row) != _scope(source) for row in (evidence, link))
            or not _matches_data(evidence, _evidence_data(wait, wait_row, evidence_id, kind, committed, evidence_payload))
            or not _matches_data(link, _link_data(wait, wait_row, evidence, kind))
            or successor.execution_id != successor_id
            or (successor.input_data or {}).get("source") != vocab.resume_source
            or (successor.input_data or {}).get("metadata", {}).get(vocab.resume_key)
            != _locator(wait, evidence_id, turn_id)):
        raise ParkVerificationRequired("park successor lacks an exact verified journal link")
    return evidence_id


async def _committed_verdict(db, execution_id: UUID, kind: ParkKind, evidence_id: UUID) -> str:
    """The verdict the committed evidence row carries, re-validated.

    A re-reading caller does not know which verdict settled the park, so it is
    taken from the row rather than assumed -- but only after being checked
    against the legal verdict set.
    """
    row = await get_execution_event_by_idempotency_key(
        db, execution_id=execution_id,
        idempotency_key=f"{kind.vocabulary.idempotency_prefix}:evidence:{evidence_id}",
    )
    committed = (row.payload.get("data") or {}).get("outcome") if row is not None else None
    if committed not in PARK_VERDICTS:
        raise ParkVerificationRequired("park evidence carries an illegal verdict")
    return committed


async def _committed_evidence(
    db, execution_id: UUID, kind: ParkKind, evidence_id: UUID,
) -> Mapping | None:
    """The producer's observation, read back from the committed evidence row.

    Read from the journal rather than accepted from the caller on purpose: the
    successor's tool result is built from this, so a caller-supplied value would
    let an outcome be decorated with an observation that was never made. The row
    was already validated by :func:`load_park_link` before this is reached.

    Absent means the producer reported no observation -- a deadline or a stop --
    which is a legitimate outcome, not a defect.
    """
    row = await get_execution_event_by_idempotency_key(
        db, execution_id=execution_id,
        idempotency_key=f"{kind.vocabulary.idempotency_prefix}:evidence:{evidence_id}",
    )
    detail = (row.payload.get("data") or {}).get("evidence") if row is not None else None
    return dict(detail) if isinstance(detail, Mapping) else None


async def _resume_wait(db, source, locator):
    """Find the admitted wait a locator names, whichever kind owns it.

    The locator does not carry a kind name: locators written before a second kind
    existed must stay readable. Each registered kind is therefore asked whether
    the source's latest wait of its own kind is the one named.
    """
    try:
        wait_id = UUID(str(locator["wait_id"]))
    except (KeyError, TypeError, ValueError):
        raise ParkVerificationRequired("invalid park resume wait identity") from None
    for kind_name in registered_park_kinds():
        kind = get_park_kind(kind_name)
        row = await _latest_wait(db, source.execution_id, kind)
        if row is None:
            continue
        data = row.payload.get("data") if isinstance(row.payload, dict) else None
        if not isinstance(data, Mapping):
            continue
        # The journal row stamps its own execution/turn identity into the payload;
        # those describe the row, not the wait. A kind's round-trip proof rejects
        # producer extras, so they are removed here exactly as _matches_data does.
        binding = {key: value for key, value in data.items() if key not in {"execution_id", "turn_id"}}
        try:
            wait = kind.wait_from_binding(binding, source_execution_id=source.execution_id)
        except ParkVerificationRequired:
            continue
        if wait.wait_id == wait_id:
            return wait, kind, row
    raise ParkVerificationRequired("park resume wait is not the admitted wait")


async def load_park_resume(*, locator, execution_id: str, turn_id: str, unit_of_work, expected_scope=None):
    """Fresh pre-provider verification of an exact linked park continuation.

    Kind-neutral: the kind is discovered from the admitted wait, and every
    judgment about the link is delegated to :func:`load_park_link`, which already
    re-validates the whole evidence/link chain against journal facts.
    """
    identity = get_bound_execution_process_identity()
    try:
        source_id = UUID(locator["source_execution_id"])
        successor_id = UUID(execution_id)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ParkVerificationRequired("invalid park resume locator") from None
    if identity is None or not turn_id or source_id == successor_id:
        raise ParkVerificationRequired("park resume requires a linked owned runner")
    async with unit_of_work.open("execution.park.load_resume") as db:
        successor = await lock_execution_state_for_owned_lease(
            db, execution_id=successor_id, lease_owner=identity.lease_owner,
            process_generation=identity.process_generation,
        )
        if (successor is None or (expected_scope is not None and _scope(successor) != expected_scope)
                or await _stopped(db, successor_id)):
            raise ParkVerificationRequired("park successor has no live runner claim")
        source = await db.scalar(select(ExecutionState).where(
            ExecutionState.execution_id == source_id,
        ).with_for_update())
        if source is None or _scope(source) != _scope(successor):
            raise ParkVerificationRequired("park resume source is outside the successor scope")
        wait, kind, wait_row = await _resume_wait(db, source, locator)
        evidence_id = await load_park_link(
            db, source=source, successor=successor, turn_id=turn_id, wait=wait, kind=kind,
        )
        if locator != _locator(wait, evidence_id, turn_id):
            raise ParkVerificationRequired("park resume locator did not match the admitted proof")
        verdict = await _committed_verdict(db, source_id, kind, evidence_id)
        evidence = await _committed_evidence(db, source_id, kind, evidence_id)
        return (
            ParkWaitResume(wait, evidence_id, verdict, evidence),
            await _load_checkpoint(db, source, wait, wait_row, kind),
        )


def park_continuation_sources() -> frozenset[str]:
    """Every registered kind's continuation source name.

    Computed per call rather than at import: kinds register themselves as their
    modules load, so a module-level snapshot could be empty or partial depending
    on import order.
    """
    return frozenset(
        get_park_kind(name).vocabulary.resume_source for name in registered_park_kinds()
    )


async def load_park_recovery_cut(db, *, source, successor, turn_id: str) -> int:
    """The source journal cut a park continuation inherits.

    Mirrors the browser-auth link: the wait admission row is the boundary, so the
    predecessor's work is everything before it and the park itself is everything
    after. The cut is derived from the committed wait row rather than from
    successor metadata, and the whole evidence/link chain is re-validated by
    :func:`load_park_link` instead of being re-derived here.
    """
    metadata = (successor.input_data or {}).get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    locator = None
    for kind_name in registered_park_kinds():
        candidate = metadata.get(get_park_kind(kind_name).vocabulary.resume_key)
        if candidate is not None:
            locator = candidate
            break
    if not isinstance(locator, Mapping):
        raise ParkVerificationRequired("park continuation carries no resume locator")
    wait, kind, wait_row = await _resume_wait(db, source, locator)
    await load_park_link(
        db, source=source, successor=successor, turn_id=turn_id, wait=wait, kind=kind
    )
    return wait_row.seq - 1


async def consume_park_receipt(
    resume: ParkWaitResume,
    *,
    unit_of_work,
    execution_id: str,
    session_id: str,
    user_id: str,
    ai_instance_id: str,
    turn_id: str,
) -> None:
    """Claim one verified park outcome under the current successor lease and slot.

    The producer/admission owner serializes against the same source row. If this
    is interrupted after consumption commits but before result settlement, replay
    fails closed: a consumed receipt alone is not a recovery recipe.
    """
    if not isinstance(resume, ParkWaitResume):
        raise ParkVerificationRequired("invalid park resume")
    wait = resume.wait
    kind = validate_park_wait(wait)
    validate_park_verdict(resume.verdict)
    vocab = kind.vocabulary
    binding = kind.journal_binding(wait)
    identity = get_bound_execution_process_identity()
    scope = (user_id, session_id, ai_instance_id)
    if identity is None or not all((*scope, turn_id)) or not callable(getattr(unit_of_work, "open", None)):
        raise ParkVerificationRequired("park requires a bound runner claim")
    try:
        successor_id = UUID(execution_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ParkVerificationRequired("invalid park successor identity") from exc
    source_id = wait.source_execution_id
    if successor_id == source_id:
        raise ParkVerificationRequired("park requires a linked successor")
    async with unit_of_work.open(f"execution.{vocab.uow_namespace}.consume") as db:
        successor = await lock_execution_state_for_owned_lease(
            db, execution_id=successor_id, lease_owner=identity.lease_owner,
            process_generation=identity.process_generation,
        )
        if successor is None or successor.recovery_source_execution_id != source_id or _scope(successor) != scope:
            raise ParkVerificationRequired("park successor claim does not match the wait")
        source = await db.scalar(select(ExecutionState).where(
            ExecutionState.execution_id == source_id,
        ).with_for_update())
        if (
            source is None or _scope(source) != scope or source.status != ExecutionStatus.INTERRUPTED
            or source.recovery_disposition not in (
                ExecutionRecoveryDisposition.RECURSION_HITL_PARKED,
                ExecutionRecoveryDisposition.CONTINUATION_CREATED,
            )
        ):
            raise ParkVerificationRequired("park source does not own a parked wait")
        wait_row = await _latest_wait(db, source_id, kind)
        if (await _stopped(db, source_id, successor_id) or wait_row is None
                or wait_row.source != vocab.wait_source or _scope(wait_row) != scope
                or wait_row.turn_id != turn_id or not _matches_data(wait_row, binding)):
            raise ParkVerificationRequired("park receipt is not for the current wait")
        evidence = await db.scalar(select(ExecutionEventJournal).where(
            ExecutionEventJournal.execution_id == source_id,
            ExecutionEventJournal.event_type == vocab.evidence_event,
            ExecutionEventJournal.seq > wait_row.seq,
        ).order_by(ExecutionEventJournal.seq.desc()).limit(1))
        # Rebuild the expected evidence shape with the same owner that wrote it.
        # Reconstructing it by hand here dropped the ``evidence`` detail, so any
        # park settled with an observation (every watcher wake) failed to consume.
        evidence_payload = (evidence.payload.get("data") or {}).get("evidence") if evidence is not None else None
        expected = _evidence_data(
            wait, wait_row, resume.evidence_id, kind, resume.verdict, evidence_payload
        )
        if (
            evidence is None or evidence.source != vocab.evidence_source
            or evidence.idempotency_key != f"{vocab.idempotency_prefix}:evidence:{resume.evidence_id}"
            or _scope(evidence) != scope or evidence.turn_id != turn_id
            or not _matches_data(evidence, expected)
        ):
            raise ParkVerificationRequired("park producer evidence did not verify")
        consume_key = f"{vocab.idempotency_prefix}:consumed:{wait.wait_id}"
        if await get_execution_event_by_idempotency_key(db, execution_id=source_id, idempotency_key=consume_key):
            raise ParkVerificationRequired("park receipt was already consumed")
        row = await append_execution_event(
            db, execution_id=source_id, turn_id=turn_id, event_type=vocab.consumed_event,
            source=vocab.wait_source, idempotency_key=consume_key,
            data={
                "wait_id": str(wait.wait_id), "evidence_id": str(resume.evidence_id),
                "successor_execution_id": str(successor_id),
            },
        )
        if not getattr(row, "_kait_created", False):
            raise ParkVerificationRequired("park receipt was already consumed")
        await db.commit()


async def park_execution(
    wait: ParkWait,
    *,
    transcript: list[dict],
    turn_id: str,
    unit_of_work,
    owner_user_id: UUID,
    session_id: UUID,
) -> None:
    """Commit one park: checkpoint, wait admission, slot release, parked state.

    Kind-neutral by construction: the only kind-specific inputs are the wait's
    own identity and the kind's journal vocabulary. The transition order and its
    fences are shared, so a new kind cannot invent a weaker park than the one
    already proven by the OTP path.

    The lease and session slot are released here. Holding either would block the
    session, and a park that keeps its slot is indistinguishable from a hung turn.
    """
    kind = validate_park_wait(wait)
    vocab = kind.vocabulary
    kind.require_transcript(wait, transcript)
    identity = get_bound_execution_process_identity()
    slot = get_bound_session_runnable_slot_receipt()
    if identity is None or slot is None or not turn_id:
        raise ParkVerificationRequired("park requires the live runner claim")
    async with unit_of_work.open(f"execution.{vocab.uow_namespace}.park") as db:
        source = await lock_execution_state_for_owned_lease(
            db, execution_id=wait.source_execution_id, lease_owner=identity.lease_owner,
            process_generation=identity.process_generation,
        )
        if (source is None or source.user_id != owner_user_id or source.session_id != session_id
                or await _stopped(db, wait.source_execution_id)
                or await _latest_wait(db, wait.source_execution_id, kind)):
            raise ParkVerificationRequired("park source/stop fence changed")
        await _assert_exact_tool_cut(db, source, wait, turn_id, kind)
        checkpoint = await append_execution_event(
            db, execution_id=source.execution_id, turn_id=turn_id, event_type=vocab.checkpoint_event,
            source=vocab.wait_source,
            idempotency_key=f"{vocab.idempotency_prefix}:checkpoint:{wait.wait_id}",
            data={"wait_id": str(wait.wait_id), "pre_wait_transcript": transcript},
        )
        admission = await append_execution_event(
            db, execution_id=source.execution_id, turn_id=turn_id, event_type=vocab.wait_event,
            source=vocab.wait_source,
            idempotency_key=f"{vocab.idempotency_prefix}:wait:{wait.wait_id}",
            data=kind.journal_binding(wait),
        )
        if (not all(getattr(row, "_kait_created", False) for row in (checkpoint, admission))
                or admission.seq != checkpoint.seq + 1):
            raise ParkVerificationRequired("park conflicted with an existing receipt")
        if not await release_session_runnable_slot(
            db, user_id=slot.user_id, session_id=slot.session_id, ai_instance_id=slot.ai_instance_id,
            execution_id=slot.execution_id, lease_owner=slot.lease_owner,
            process_generation=slot.process_generation, owner_epoch=slot.owner_epoch,
        ):
            raise ParkVerificationRequired("park lost the session slot")
        now = datetime.now(UTC)
        source.status = ExecutionStatus.INTERRUPTED
        source.recovery_disposition = ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
        source.error_info = {
            "reason": vocab.park_reason, "reason_category": "hitl", "wait_seq": admission.seq,
        }
        source.updated_at = source.completed_at = now
        source.lease_owner = source.process_generation = source.lease_expires_at = None
        await db.commit()


async def commit_park_evidence(
    wait: ParkWait,
    *,
    verdict: str,
    producer: str,
    turn_id: str,
    owner_user_id: UUID,
    session_id: UUID,
    evidence: Mapping | None = None,
    session_factory=None,
    enqueue_execution=None,
) -> UUID:
    """Commit one producer's outcome and admit exactly one successor execution.

    ``verdict="timed_out"`` is a legitimate outcome, not a failure: the successor
    resumes and decides whether to keep waiting, ask the owner, or stop.
    """
    kind = validate_park_wait(wait)
    validate_park_verdict(verdict)
    if not wait.allows_producer(producer):
        raise ParkVerificationRequired(f"producer {producer!r} may not resume this park")
    vocab = kind.vocabulary
    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

        enqueue_execution = enqueue_graph_execution
    identity = build_execution_process_identity(component=producer)
    evidence_id, successor_id = _link_ids(wait, kind)
    uow = SQLAlchemyOrchestrationUnitOfWork(session_factory=lambda **_: session_factory())
    async with uow.open(f"execution.{vocab.uow_namespace}.admit") as db:
        source = await db.get(ExecutionState, wait.source_execution_id)
        if (source is None or source.user_id != owner_user_id or source.session_id != session_id
                or not all(_scope(source))):
            raise ParkVerificationRequired("park evidence producer does not own the source")
        # Same session lock order as the common continuation owner; the source row
        # serializes the producer against stop, wait replacement, and consumption.
        await lock_session_continuation_scope(
            db, user_id=owner_user_id, session_id=session_id, ai_instance_id=source.ai_instance_id,
        )
        await db.refresh(source, with_for_update=True)
        wait_row = await _current_wait(db, source, wait, turn_id, kind)
        await _load_checkpoint(db, source, wait, wait_row, kind)
        if source.recovery_disposition == ExecutionRecoveryDisposition.CONTINUATION_CREATED:
            successor = await db.get(ExecutionState, successor_id)
            if successor is None:
                raise ParkVerificationRequired("park committed successor is missing")
            await load_park_link(db, source=source, successor=successor, turn_id=turn_id, wait=wait, kind=kind)
            if successor.status != ExecutionStatus.PENDING:
                return successor_id
        else:
            if not _parked(source) or any((source.lease_owner, source.process_generation, source.lease_expires_at)):
                raise ParkVerificationRequired("park source is not durably parked")
            if await _prompt_closed(db, wait_row, kind):
                raise ParkVerificationRequired("park wait is already closed")
            await _assert_exact_tool_cut(db, source, wait, turn_id, kind)
            evidence_row = await append_execution_event(
                db, execution_id=source.execution_id, turn_id=turn_id, event_type=vocab.evidence_event,
                source=vocab.evidence_source,
                idempotency_key=f"{vocab.idempotency_prefix}:evidence:{evidence_id}",
                data=_evidence_data(wait, wait_row, evidence_id, kind, verdict, evidence),
            )
            successor = await create_execution_state(
                db, execution_id=successor_id, session_id=source.session_id,
                ai_instance_id=source.ai_instance_id, user_id=source.user_id,
                recovery_source_execution_id=source.execution_id,
                input_data=mark_session_continuation_candidate({
                    "source": vocab.resume_source, "session_id": str(session_id),
                    "ai_instance_id": str(source.ai_instance_id),
                    "user_message": "", "input_type": "text", "attachments": [], "interrupt_mode": "save",
                    "metadata": {"source": vocab.resume_source, "turn_id": turn_id, "is_meta": True,
                                 "user_visible_projection": False,
                                 "exclude_from_compaction_original_user_prompt": True,
                                 "visibility": "model_context",
                                 vocab.resume_key: _locator(wait, evidence_id, turn_id),
                                 "actor": {"kind": "tool_result", "origin": "tool_output",
                                           "id": wait.tool_call_id,
                                           "account_id": str(owner_user_id),
                                           "name": vocab.actor_name}},
                }, source=vocab.resume_source),
            )
            link = await append_execution_event(
                db, execution_id=source.execution_id, turn_id=turn_id, event_type=vocab.link_event,
                source=vocab.wait_source,
                idempotency_key=f"{vocab.idempotency_prefix}:successor:{wait.wait_id}",
                data=_link_data(wait, wait_row, evidence_row, kind),
            )
            if (not all(getattr(row, "_kait_created", False) for row in (evidence_row, link))
                    or link.seq != evidence_row.seq + 1):
                raise ParkVerificationRequired("park evidence/link conflicted")
            source.recovery_disposition = ExecutionRecoveryDisposition.CONTINUATION_CREATED
        if await _stopped(db, successor_id):
            raise ParkVerificationRequired("park successor is stopped")
        admission = await admit_session_continuation(
            db, state=successor, process_generation=identity.process_generation,
        )
        if admission.state not in {ADMISSION_STATE_RUNNABLE, ADMISSION_STATE_DEFERRED}:
            raise ParkVerificationRequired("park successor admission was suppressed")
        if admission.should_enqueue and (
            not admission.publication_claim_token
            or admission.publication_process_generation != identity.process_generation
        ):
            raise ParkVerificationRequired("park publication claim is incomplete")
        await db.commit()
    if admission.should_enqueue:
        await publish_session_continuation_exact_claim(
            execution_id=successor_id, claim_token=admission.publication_claim_token,
            process_generation=identity.process_generation, session_factory=session_factory,
            enqueue_execution=enqueue_execution,
        )
    return successor_id
