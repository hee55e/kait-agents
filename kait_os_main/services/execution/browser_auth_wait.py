"""Owned browser-auth execution transitions. No credential or browser I/O here."""
from __future__ import annotations

from uuid import UUID, uuid5

from sqlalchemy import select

from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.browser_auth_wait import (
    BROWSER_AUTH_RESUME_KEY as RESUME_KEY,
)
from kait_os_main.core.execution.browser_auth_wait import (
    BROWSER_AUTH_RESUME_SOURCE as RESUME_SOURCE,
)
from kait_os_main.core.execution.browser_auth_wait import (
    BrowserAuthParkRequested,
    BrowserAuthPrompt,
    BrowserAuthVerificationRequired,
    BrowserAuthWait,
    BrowserAuthWaitResume,
    matches_browser_auth_tool_args,
    require_browser_auth_transcript,
)
from kait_os_main.core.execution.park_kinds.browser_auth import (
    BROWSER_AUTH_VERIFIER_PRODUCER,
    park_from_legacy,
)
from kait_os_main.core.execution.park_wait import (
    PARK_VERDICT_VERIFIED_SUCCESS,
    ParkVerificationRequired,
)
from kait_os_main.crud.execution.crud_execution_event_journal import get_execution_event_by_idempotency_key
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition, ExecutionState, ExecutionStatus
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.execution_lease import lock_execution_state_for_owned_lease
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.park_evidence import commit_park_evidence, park_execution
from kait_os_main.services.execution.process_identity import (
    get_bound_execution_process_identity,
)
from kait_os_main.services.execution.restart_recovery_classification import (
    EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    tool_barrier_identity,
)
from kait_os_main.services.execution.tool_occurrence_settlement import (
    TOOL_CLIENT_EVENT_TYPE,
    TOOL_TERMINAL_EVENT_TYPES,
    client_tool_event_is_terminal,
    shell_background_terminal_settlements,
    tool_terminal_event_is_semantically_settled,
)

WAIT_EVENT = "browser_auth_wait_admitted"
WAIT_SOURCE = "execution_browser_auth_wait"
EVIDENCE_EVENT = "browser_auth_verification_committed"
EVIDENCE_SOURCE = "browser_auth_verifier"
CONSUMED_EVENT = "browser_auth_receipt_consumed"
PROMPT_EVENT = "browser_auth_prompt_committed"
CHECKPOINT_EVENT = "browser_auth_pre_wait_transcript_committed"
LINK_EVENT = "browser_auth_successor_admitted"


async def _stopped(db, *execution_ids) -> bool:
    journal = ExecutionEventJournal
    return await db.scalar(select(journal.seq).where(
        journal.execution_id.in_(execution_ids),
        journal.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    ).limit(1)) is not None


async def _assert_exact_tool_cut(db, source, wait: BrowserAuthWait, turn_id: str) -> None:
    journal = ExecutionEventJournal
    rows = list((await db.scalars(select(journal).where(
        journal.execution_id == source.execution_id,
    ).order_by(journal.seq).limit(5001))).all())
    if len(rows) > 5000 or any(row.seq != i or _scope(row) != _scope(source) for i, row in enumerate(rows, 1)):
        raise BrowserAuthVerificationRequired("browser auth journal cut is incomplete")
    shell = shell_background_terminal_settlements(rows)
    unresolved = set()
    target = f"call:{wait.tool_call_id}"
    exact_intent = False
    for row in rows:
        kind = row.event_type
        if kind == "shell_background_task" and row.seq in shell:
            unresolved.discard(shell[row.seq])
        if kind not in TOOL_TERMINAL_EVENT_TYPES | {"tool_call", "tool_call_start", TOOL_CLIENT_EVENT_TYPE}:
            continue
        data = row.payload.get("data") or {}
        identity = tool_barrier_identity(data)
        if not identity:
            raise BrowserAuthVerificationRequired("browser auth has an unbound tool barrier")
        if kind in {"tool_call", "tool_call_start"} and identity == target:
            args = data.get("tool_args", data.get("arguments"))
            if (row.turn_id != turn_id or data.get("tool_name") != "browser"
                    or not matches_browser_auth_tool_args(wait, args)):
                raise BrowserAuthVerificationRequired("browser auth occurrence disagrees with journal intent")
            exact_intent = True
        settled = (kind in TOOL_TERMINAL_EVENT_TYPES and (
            shell.get(row.seq) == identity or tool_terminal_event_is_semantically_settled(kind, data)
        )) or (kind == TOOL_CLIENT_EVENT_TYPE and client_tool_event_is_terminal(data))
        if settled:
            if identity == target:
                raise BrowserAuthVerificationRequired("browser auth occurrence already has a result")
            unresolved.discard(identity)
        else:
            unresolved.add(identity)
    if not exact_intent or unresolved != {target}:
        raise BrowserAuthVerificationRequired("browser auth requires exactly one unresolved browser occurrence")


async def park_browser_auth_wait(request: BrowserAuthParkRequested, *, unit_of_work, turn_id: str) -> None:
    """Commit the browser-auth park through the kind-neutral park core.

    Kept as the browser-auth entry point so the recursion boundary and its
    exception contract stay unchanged. The transition itself -- checkpoint, wait
    admission, exact live slot release, parked state -- is owned by
    :func:`park_execution`, which is where every park kind now converges.
    """
    offer = request.offer
    try:
        await park_execution(
            park_from_legacy(offer.wait, producers=(BROWSER_AUTH_VERIFIER_PRODUCER,)),
            transcript=request.transcript,
            turn_id=turn_id,
            unit_of_work=unit_of_work,
            owner_user_id=offer.owner_user_id,
            session_id=offer.session_id,
        )
    except ParkVerificationRequired as exc:
        raise BrowserAuthVerificationRequired(str(exc)) from None


def _wait_from_row(row) -> BrowserAuthWait:
    data = row.payload["data"]
    return BrowserAuthWait(
        source_execution_id=row.execution_id, wait_id=UUID(data["wait_id"]),
        challenge_id=UUID(data["challenge_id"]), tool_call_id=data["tool_call_id"],
        browser_runtime_id=data["browser_runtime_id"], browser_session_id=data["browser_session_id"],
        browser_target_id=data["browser_target_id"], browser_generation=data["browser_generation"],
        recursion_id=data["recursion_id"], iteration=data["iteration"],
    )


async def _current_wait(db, source, wait, turn_id):
    row = await _latest_wait(db, source.execution_id)
    if (row is None or row.source != WAIT_SOURCE or row.turn_id != turn_id
            or _scope(row) != _scope(source) or not _matches_data(row, wait.journal_binding())
            or row.idempotency_key != f"browser-auth:wait:{wait.wait_id}"
            or await _stopped(db, source.execution_id)):
        raise BrowserAuthVerificationRequired("browser auth wait does not match the current source")
    return row


async def _load_checkpoint(db, source, wait, wait_row):
    row = await get_execution_event_by_idempotency_key(
        db, execution_id=source.execution_id, idempotency_key=f"browser-auth:checkpoint:{wait.wait_id}",
    )
    if (row is None or row.source != WAIT_SOURCE or row.event_type != CHECKPOINT_EVENT
            or row.seq + 1 != wait_row.seq or row.turn_id != wait_row.turn_id or _scope(row) != _scope(source)):
        raise BrowserAuthVerificationRequired("browser auth checkpoint is not the admitted wait prefix")
    transcript = row.payload.get("data", {}).get("pre_wait_transcript")
    require_browser_auth_transcript(wait, transcript)
    if not _matches_data(row, {"wait_id": str(wait.wait_id), "pre_wait_transcript": transcript}):
        raise BrowserAuthVerificationRequired("browser auth checkpoint payload mismatch")
    return transcript


async def verify_parked_browser_auth_wait(wait, *, unit_of_work, turn_id, owner_user_id, session_id):
    """Re-read the committed source before allowing registration of a live challenge."""
    async with unit_of_work.open("execution.browser_auth_wait.verify_park") as db:
        source = await db.get(ExecutionState, wait.source_execution_id)
        if not _parked(source) or source.user_id != owner_user_id or source.session_id != session_id:
            raise BrowserAuthVerificationRequired("browser auth park was not verified")
        wait_row = await _current_wait(db, source, wait, turn_id)
        await _load_checkpoint(db, source, wait, wait_row)
        if await _prompt_closed(db, wait_row):
            raise BrowserAuthVerificationRequired("browser auth wait is already closed")

def _evidence_data(wait, wait_row, evidence_id):
    return {**wait.journal_binding(), "wait_seq": wait_row.seq, "evidence_id": str(evidence_id),
            "outcome": "verified_success"}


def _link_ids(wait):
    return uuid5(wait.wait_id, "verified-browser-auth"), uuid5(wait.wait_id, "browser-auth-successor")


def _link_data(wait_row, evidence):
    return {"wait_seq": wait_row.seq, "evidence_seq": evidence.seq,
            "successor_execution_id": str(_link_ids(_wait_from_row(wait_row))[1])}


def _locator(wait, evidence_id, turn_id):
    return {"source_execution_id": str(wait.source_execution_id), "wait_id": str(wait.wait_id),
            "evidence_id": str(evidence_id), "source_turn_id": turn_id}


async def load_browser_auth_link(db, *, source, successor, turn_id: str):
    """Validate the atomic link against journal facts; request metadata is a locator."""
    if (source is None or source.status != ExecutionStatus.INTERRUPTED
            or source.recovery_disposition != ExecutionRecoveryDisposition.CONTINUATION_CREATED
            or successor.recovery_source_execution_id != source.execution_id or _scope(source) != _scope(successor)):
        raise BrowserAuthVerificationRequired("browser auth source/successor relationship is not committed")
    wait_row = await _latest_wait(db, source.execution_id)
    if wait_row is None:
        raise BrowserAuthVerificationRequired("browser auth source wait is missing")
    wait = _wait_from_row(wait_row)
    await _current_wait(db, source, wait, turn_id)
    evidence_id, successor_id = _link_ids(wait)
    evidence = await get_execution_event_by_idempotency_key(
        db, execution_id=source.execution_id, idempotency_key=f"browser-auth:evidence:{evidence_id}",
    )
    link = await get_execution_event_by_idempotency_key(
        db, execution_id=source.execution_id, idempotency_key=f"browser-auth:successor:{wait.wait_id}",
    )
    latest = await db.scalar(select(ExecutionEventJournal.seq).where(
        ExecutionEventJournal.execution_id == source.execution_id,
        ExecutionEventJournal.event_type == EVIDENCE_EVENT,
    ).order_by(ExecutionEventJournal.seq.desc()).limit(1))
    if (evidence is None or link is None or evidence.seq != latest or evidence.seq <= wait_row.seq
            or link.seq != evidence.seq + 1 or evidence.source != EVIDENCE_SOURCE
            or evidence.event_type != EVIDENCE_EVENT or link.source != WAIT_SOURCE or link.event_type != LINK_EVENT
            or any(row.turn_id != turn_id or _scope(row) != _scope(source) for row in (evidence, link))
            or not _matches_data(evidence, _evidence_data(wait, wait_row, evidence_id))
            or not _matches_data(link, _link_data(wait_row, evidence))
            or successor.execution_id != successor_id or (successor.input_data or {}).get("source") != RESUME_SOURCE
            or (successor.input_data or {}).get("metadata", {}).get(RESUME_KEY) != _locator(wait, evidence_id, turn_id)):
        raise BrowserAuthVerificationRequired("browser auth successor lacks an exact verified journal link")
    return BrowserAuthWaitResume(wait, evidence_id), wait_row


async def coordinate_verified_browser_auth(
    wait: BrowserAuthWait, *, turn_id: str, owner_user_id: UUID, session_id: UUID,
    session_factory=None, enqueue_execution=None,
) -> UUID:
    """Verifier-only ingress; delegates to the kind-neutral park evidence core.

    Kept as the browser-auth entry point so callers and their exception contract
    stay unchanged. The transition itself -- evidence, successor, link,
    continuation admission, exact publication claim -- is owned by
    :func:`commit_park_evidence`, which is where every park kind now converges.
    """
    try:
        return await commit_park_evidence(
            park_from_legacy(wait, producers=(BROWSER_AUTH_VERIFIER_PRODUCER,)),
            verdict=PARK_VERDICT_VERIFIED_SUCCESS,
            producer=BROWSER_AUTH_VERIFIER_PRODUCER,
            turn_id=turn_id,
            owner_user_id=owner_user_id,
            session_id=session_id,
            session_factory=session_factory,
            enqueue_execution=enqueue_execution,
        )
    except ParkVerificationRequired as exc:
        raise BrowserAuthVerificationRequired(str(exc)) from None


async def load_browser_auth_resume(*, locator, execution_id: str, turn_id: str, unit_of_work, expected_scope=None):
    """Fresh pre-provider verification of exact linked runner, proof, and transcript."""
    identity = get_bound_execution_process_identity()
    try:
        source_id = UUID(locator["source_execution_id"])
        successor_id = UUID(execution_id)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise BrowserAuthVerificationRequired("invalid browser auth resume locator") from None
    if identity is None or not turn_id or source_id == successor_id:
        raise BrowserAuthVerificationRequired("browser auth resume requires a linked owned runner")
    async with unit_of_work.open("execution.browser_auth_wait.load_resume") as db:
        successor = await lock_execution_state_for_owned_lease(
            db, execution_id=successor_id, lease_owner=identity.lease_owner, process_generation=identity.process_generation,
        )
        if (successor is None or (expected_scope is not None and _scope(successor) != expected_scope)
                or await _stopped(db, successor_id)):
            raise BrowserAuthVerificationRequired("browser auth successor has no live runner claim")
        source = await db.scalar(select(ExecutionState).where(ExecutionState.execution_id == source_id).with_for_update())
        resume, wait_row = await load_browser_auth_link(db, source=source, successor=successor, turn_id=turn_id)
        if locator != _locator(resume.wait, resume.evidence_id, turn_id):
            raise BrowserAuthVerificationRequired("browser auth resume locator did not match the admitted proof")
        return resume, await _load_checkpoint(db, source, resume.wait, wait_row)

def _matches_data(row: ExecutionEventJournal, expected: dict) -> bool:
    data = row.payload.get("data") if isinstance(row.payload, dict) else None
    # The journal writer may add execution/turn fields; no producer extras cross.
    return isinstance(data, dict) and all(
        key not in data or data[key] == str(getattr(row, key)) for key in ("execution_id", "turn_id")
    ) and {
        key: value for key, value in data.items() if key not in {"execution_id", "turn_id"}
    } == expected and all(type(data[key]) is type(value) for key, value in expected.items())


def _scope(row) -> tuple:
    return tuple(str(value or "") for value in (row.user_id, row.session_id, row.ai_instance_id))


async def _latest_wait(db, execution_id: UUID):
    return await db.scalar(select(ExecutionEventJournal).where(
        ExecutionEventJournal.execution_id == execution_id,
        ExecutionEventJournal.event_type == WAIT_EVENT,
    ).order_by(ExecutionEventJournal.seq.desc()).limit(1))


async def _prompt_closed(db, wait_row) -> bool:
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
        journal.event_type.in_((EVIDENCE_EVENT, CONSUMED_EVENT)),
    ).limit(1))
    return later_outcome is not None


def _parked(state) -> bool:
    return (
        getattr(state, "status", None) == ExecutionStatus.INTERRUPTED
        and getattr(state, "recovery_disposition", None) == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
        and all(_scope(state))
    )


async def commit_browser_auth_prompt(
    wait: BrowserAuthWait, prompt: BrowserAuthPrompt, *, unit_of_work, turn_id: str,
) -> dict | None:
    """Commit display metadata for a browser-authorized, already parked exact wait.

    The internal caller must establish exact-guest challenge liveness before
    invoking this hook. The private journal record is committed before delivery
    to the ordinary execution stream; it cannot mint a generic HITL token.
    """
    binding = wait.journal_binding()
    async with unit_of_work.open("execution.browser_auth_wait.prompt") as db:
        source = await db.scalar(select(ExecutionState).where(
            ExecutionState.execution_id == wait.source_execution_id,
        ).with_for_update())
        wait_row = await _latest_wait(db, wait.source_execution_id) if _parked(source) else None
        if (
            wait_row is None or wait_row.source != WAIT_SOURCE or _scope(wait_row) != _scope(source)
            or wait_row.turn_id != turn_id or not _matches_data(wait_row, binding)
            or await _prompt_closed(db, wait_row)
        ):
            raise BrowserAuthVerificationRequired("browser auth prompt does not match current parked wait")
        data = prompt.request_data(wait=wait, session_id=source.session_id, pending=True)
        row = await append_execution_event(
            db, execution_id=wait.source_execution_id, turn_id=turn_id,
            event_type=PROMPT_EVENT, source=WAIT_SOURCE,
            idempotency_key=f"browser-auth:prompt:{wait.wait_id}",
            data={"wait_seq": wait_row.seq, "browser_auth": data["browser_auth"]},
        )
        created = getattr(row, "_kait_created", False)
        await db.commit()
    if not created:
        return None
    event = {"event": EventType.HITL_REQUEST.value, "data": data}
    async with get_event_bus() as bus:
        await bus.publish(str(wait.source_execution_id), event)
    return event


async def load_browser_auth_prompt_residue(db, *, state: ExecutionState) -> dict | None:
    """Render an owner-scoped restored prompt, never an unverified submit capability."""
    if not _parked(state):
        return None
    wait_row = await _latest_wait(db, state.execution_id)
    if wait_row is None or wait_row.source != WAIT_SOURCE or _scope(wait_row) != _scope(state):
        return None
    try:
        binding = wait_row.payload["data"]
        wait = BrowserAuthWait(
            source_execution_id=state.execution_id, wait_id=UUID(binding["wait_id"]),
            challenge_id=UUID(binding["challenge_id"]), tool_call_id=binding["tool_call_id"],
            browser_runtime_id=binding["browser_runtime_id"], browser_session_id=binding["browser_session_id"],
            browser_target_id=binding["browser_target_id"], browser_generation=binding["browser_generation"],
            recursion_id=binding["recursion_id"], iteration=binding["iteration"],
        )
        if not _matches_data(wait_row, wait.journal_binding()) or await _prompt_closed(db, wait_row):
            return None
        row = await get_execution_event_by_idempotency_key(
            db, execution_id=state.execution_id, idempotency_key=f"browser-auth:prompt:{wait.wait_id}",
        )
        if (
            row is None or row.event_type != PROMPT_EVENT or row.source != WAIT_SOURCE
            or _scope(row) != _scope(state) or row.turn_id != wait_row.turn_id or row.seq <= wait_row.seq
        ):
            return None
        raw = row.payload["data"]["browser_auth"]
        prompt = BrowserAuthPrompt(wait.challenge_id, raw["origin"])
        if not _matches_data(row, {"wait_seq": wait_row.seq, "browser_auth": prompt.metadata()}):
            return None
        return prompt.request_data(wait=wait, session_id=state.session_id, pending=False)
    except (BrowserAuthVerificationRequired, KeyError, TypeError, ValueError, AttributeError):
        return None


async def consume_browser_auth_receipt(
    resume: BrowserAuthWaitResume,
    *,
    unit_of_work,
    execution_id: str,
    session_id: str,
    user_id: str,
    ai_instance_id: str,
    turn_id: str,
) -> None:
    """Claim one verified outcome under the current successor lease and slot.

    The verifier/admission owner serializes against the same source row. If
    interrupted after consumption commits but before result settlement, fail
    closed on replay; a consumed receipt alone is not a recovery recipe.
    """
    if not isinstance(resume.wait, BrowserAuthWait) or not isinstance(resume.evidence_id, UUID) or not resume.evidence_id.int:
        raise BrowserAuthVerificationRequired("invalid browser auth evidence reference")
    binding = resume.wait.journal_binding()
    identity = get_bound_execution_process_identity()
    scope = (user_id, session_id, ai_instance_id)
    if identity is None or not all((*scope, turn_id)) or not callable(getattr(unit_of_work, "open", None)):
        raise BrowserAuthVerificationRequired("browser auth requires a bound runner claim")
    try:
        successor_id = UUID(execution_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise BrowserAuthVerificationRequired("invalid browser auth successor identity") from exc
    source_id = resume.wait.source_execution_id
    if successor_id == source_id:
        raise BrowserAuthVerificationRequired("browser auth requires a linked successor")
    async with unit_of_work.open("execution.browser_auth_wait.consume") as db:
        successor = await lock_execution_state_for_owned_lease(
            db, execution_id=successor_id, lease_owner=identity.lease_owner,
            process_generation=identity.process_generation,
        )
        if successor is None or successor.recovery_source_execution_id != source_id or _scope(successor) != scope:
            raise BrowserAuthVerificationRequired("browser auth successor claim does not match the wait")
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
            raise BrowserAuthVerificationRequired("browser auth source does not own a parked wait")
        stop = await db.scalar(select(ExecutionEventJournal.seq).where(
            ExecutionEventJournal.execution_id.in_((source_id, successor_id)),
            ExecutionEventJournal.event_type == EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
        ).limit(1))
        wait = await db.scalar(select(ExecutionEventJournal).where(
            ExecutionEventJournal.execution_id == source_id,
            ExecutionEventJournal.event_type == WAIT_EVENT,
        ).order_by(ExecutionEventJournal.seq.desc()).limit(1))
        if stop is not None or wait is None or wait.source != WAIT_SOURCE or _scope(wait) != scope or wait.turn_id != turn_id or not _matches_data(wait, binding):
            raise BrowserAuthVerificationRequired("browser auth receipt is not for the current wait")
        evidence = await db.scalar(select(ExecutionEventJournal).where(
            ExecutionEventJournal.execution_id == source_id,
            ExecutionEventJournal.event_type == EVIDENCE_EVENT,
            ExecutionEventJournal.seq > wait.seq,
        ).order_by(ExecutionEventJournal.seq.desc()).limit(1))
        expected = {
            **binding, "wait_seq": wait.seq, "evidence_id": str(resume.evidence_id),
            "outcome": "verified_success",
        }
        if (
            evidence is None or evidence.source != EVIDENCE_SOURCE
            or evidence.idempotency_key != f"browser-auth:evidence:{resume.evidence_id}"
            or _scope(evidence) != scope or evidence.turn_id != turn_id
            or not _matches_data(evidence, expected)
        ):
            raise BrowserAuthVerificationRequired("browser auth producer evidence did not verify")
        consume_key = f"browser-auth:consumed:{resume.wait.wait_id}"
        if await get_execution_event_by_idempotency_key(db, execution_id=source_id, idempotency_key=consume_key):
            raise BrowserAuthVerificationRequired("browser auth receipt was already consumed")
        row = await append_execution_event(
            db, execution_id=source_id, turn_id=turn_id, event_type=CONSUMED_EVENT,
            source=WAIT_SOURCE, idempotency_key=consume_key,
            data={"wait_id": str(resume.wait.wait_id), "evidence_id": str(resume.evidence_id),
                  "successor_execution_id": str(successor_id)},
        )
        if not getattr(row, "_kait_created", False):
            raise BrowserAuthVerificationRequired("browser auth receipt was already consumed")
        await db.commit()
