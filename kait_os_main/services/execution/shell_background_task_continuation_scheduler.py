from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select

from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.core.execution.session_continuation_contract import ADMISSION_STATE_SUPPRESSED
from kait_os_main.core.execution.shell_task_prompt import (
    build_shell_background_task_continuation_user_message,
    build_shell_output_match_user_message,
)
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.db_models import database as db_runtime
from kait_os_main.core.execution.tool_background_task_contract import build_tool_background_result_ssot
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.liveness_policy import is_explicit_user_stop
from kait_os_main.services.execution.journal_writer import (
    append_execution_event_isolated,
    wait_for_pending_execution_journal_signal_flushes,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import is_terminal_execution_status
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)
from kait_os_main.services.execution.subagent_worker_continuation import (
    WorkerContinuationRefused,
    admit_worker_continuation,
    lock_worker_lineage_root_scope,
)
from kait_os_main.services.execution.session_continuation_admission import (
    admit_session_continuation,
    get_session_continuation_admission,
    lock_session_continuation_scope,
    mark_session_continuation_candidate,
    mark_session_continuation_enqueue_result,
)
from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

SHELL_BACKGROUND_TASK_FACT_EVENT_TYPE = "shell_background_task"
SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE = "shell_background_task_terminal_continuation"
SHELL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY = "shell_background_task_terminal_continuation"
# Non-terminal match facts use their own journal event type so terminal-only
# owners (background leaf evaluator, startup fact recovery) never see them.
SHELL_OUTPUT_MATCH_FACT_EVENT_TYPE = "shell_output_match"
SHELL_OUTPUT_MATCH_INNER_EVENT_TYPE = "shell_output_match"


def _coerce_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _extract_parent_execution_id(metadata: dict[str, Any]) -> str | None:
    for key in ("parent_execution_id", "execution_id"):
        value = coerce_optional_text(metadata.get(key))
        if value:
            return value
    return None


def _extract_parent_tool_call_id(metadata: dict[str, Any]) -> str | None:
    for key in ("parent_tool_call_id", "tool_call_id", "tool_use_id"):
        value = coerce_optional_text(metadata.get(key))
        if value:
            return value
    return None


def build_shell_background_task_continuation_execution_id(
    *,
    parent_execution_id: Any,
    command_id: Any,
    status: Any,
) -> UUID:
    parent = coerce_optional_text(parent_execution_id) or "unknown-parent"
    command = coerce_optional_text(command_id) or "unknown-command"
    terminal_status = coerce_optional_text(status) or "unknown-status"
    return uuid5(
        NAMESPACE_URL,
        f"kait:shell_background_task_terminal_continuation:{parent}:{command}:{terminal_status}",
    )


def _build_result_ssot(
    *,
    event_type: str = SHELL_BACKGROUND_TASK_FACT_EVENT_TYPE,
    parent_execution_id: str,
    command_id: str,
    idempotency_key: str,
    parent_tool_call_id: str | None,
) -> dict[str, Any]:
    result_ssot = build_tool_background_result_ssot(
        event_type=event_type,
        parent_execution_id=parent_execution_id,
        tool_task_id=command_id,
        tool_name="shell",
        tool_call_id=parent_tool_call_id,
        idempotency_key=idempotency_key,
    )
    # Preserve the shell adapter's concrete public handle while the generic
    # contract exposes tool_task_id for cross-tool consumers.
    result_ssot["command_id"] = command_id
    return result_ssot


def _build_shell_fact_data(
    *,
    snapshot: dict[str, Any],
    parent_execution_id: str,
    parent_tool_call_id: str | None,
    parent_processor_id: str | None,
    idempotency_key: str,
) -> dict[str, Any]:
    command_id = coerce_optional_text(snapshot.get("command_id")) or ""
    status = coerce_optional_text(snapshot.get("status")) or "unknown"
    result_ssot = _build_result_ssot(
        parent_execution_id=parent_execution_id,
        command_id=command_id,
        idempotency_key=idempotency_key,
        parent_tool_call_id=parent_tool_call_id,
    )
    return {
        "command_id": command_id,
        "parent_execution_id": parent_execution_id,
        "tool_call_id": parent_tool_call_id,
        "processor_id": parent_processor_id,
        "tool_name": "shell",
        "event_type": "shell_background_terminal",
        "status": status,
        "exit_code": snapshot.get("exit_code"),
        "command_success": snapshot.get("command_success"),
        "timed_out": bool(snapshot.get("timed_out")),
        "terminated_by_user": bool(snapshot.get("terminated_by_user")),
        "snapshot": snapshot,
        "result_ssot": result_ssot,
    }


def build_shell_output_match_continuation_execution_id(
    *,
    parent_execution_id: Any,
    command_id: Any,
    notification_seq: Any,
) -> UUID:
    parent = coerce_optional_text(parent_execution_id) or "unknown-parent"
    command = coerce_optional_text(command_id) or "unknown-command"
    seq = coerce_optional_text(notification_seq) or "unknown-seq"
    return uuid5(NAMESPACE_URL, f"kait:shell_output_match_continuation:{parent}:{command}:{seq}")


def _build_shell_output_match_fact_data(
    *,
    match_snapshot: dict[str, Any],
    parent_execution_id: str,
    parent_tool_call_id: str | None,
    parent_processor_id: str | None,
    idempotency_key: str,
) -> dict[str, Any]:
    command_id = coerce_optional_text(match_snapshot.get("command_id")) or ""
    return {
        "command_id": command_id,
        "parent_execution_id": parent_execution_id,
        "tool_call_id": parent_tool_call_id,
        "processor_id": parent_processor_id,
        "tool_name": "shell",
        "event_type": SHELL_OUTPUT_MATCH_INNER_EVENT_TYPE,
        "notification_seq": match_snapshot.get("notification_seq"),
        "pattern": match_snapshot.get("pattern"),
        "notify_limit": match_snapshot.get("notify_limit"),
        "lines": list(match_snapshot.get("lines") or []),
        "matched_lines_total": match_snapshot.get("matched_lines_total"),
        "suppressed_lines": match_snapshot.get("suppressed_lines"),
        "snapshot": match_snapshot,
        "result_ssot": _build_result_ssot(
            event_type=SHELL_OUTPUT_MATCH_FACT_EVENT_TYPE,
            parent_execution_id=parent_execution_id,
            command_id=command_id,
            idempotency_key=idempotency_key,
            parent_tool_call_id=parent_tool_call_id,
        ),
    }


def _continuation_user_message(fact_data: dict[str, Any]) -> str:
    if fact_data.get("event_type") == SHELL_OUTPUT_MATCH_INNER_EVENT_TYPE:
        return build_shell_output_match_user_message(match_fact_data=fact_data)
    return build_shell_background_task_continuation_user_message(shell_fact_data=fact_data)


def _build_continuation_metadata(
    *,
    parent_state: Any,
    shell_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    command_id = coerce_optional_text(shell_fact_data.get("command_id")) or ""
    parent_user_id = str(getattr(parent_state, "user_id", "") or "")
    inner_event_type = coerce_optional_text(shell_fact_data.get("event_type")) or "shell_background_terminal"
    return {
        "source": SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
        "event_type": inner_event_type,
        "actor": {
            "kind": "tool_result",
            "origin": SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            "id": command_id,
            "account_id": parent_user_id,
            "name": "shell background task",
        },
        SHELL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY: {
            "event_type": inner_event_type,
            "notification_seq": shell_fact_data.get("notification_seq"),
            "continuation_execution_id": str(continuation_execution_id),
            "parent_execution_id": str(getattr(parent_state, "execution_id", "") or ""),
            "parent_session_id": str(getattr(parent_state, "session_id", "") or ""),
            "parent_ai_instance_id": str(getattr(parent_state, "ai_instance_id", "") or ""),
            "command_id": command_id,
            "status": shell_fact_data.get("status"),
            "exit_code": shell_fact_data.get("exit_code"),
            "tool_call_id": shell_fact_data.get("tool_call_id"),
            "result_ssot": shell_fact_data.get("result_ssot"),
            "idempotency_owner": "deterministic_execution_id",
        },
        "shell_background_task_continuation": True,
        "shell_background_task_result_ssot": shell_fact_data.get("result_ssot"),
        "is_meta": True,
        "visibility": "model_context",
        "user_visible_projection": False,
    }


def build_shell_background_task_continuation_input(
    *,
    parent_state: Any,
    shell_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    continuation_input = {
        "source": SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
        "ai_instance_id": str(getattr(parent_state, "ai_instance_id", "") or ""),
        "session_id": str(getattr(parent_state, "session_id", "") or ""),
        "user_message": _continuation_user_message(shell_fact_data),
        "input_type": "text",
        "attachments": [],
        "metadata": _build_continuation_metadata(
            parent_state=parent_state,
            shell_fact_data=shell_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        "interrupt_mode": "save",
    }
    # A subagent worker parent continues as that worker (scope/lineage kept).
    from kait_os_main.core.agents.worker_contract import inherit_worker_contract_for_continuation

    return inherit_worker_contract_for_continuation(getattr(parent_state, "input_data", None), continuation_input)


async def create_shell_background_task_continuation_candidate_from_committed_fact(
    *,
    db: Any,
    parent_state: Any,
    shell_fact_data: dict[str, Any],
) -> dict[str, Any]:
    """Create only the deterministic candidate row for an already-committed fact."""

    if not isinstance(shell_fact_data, dict):
        return {"candidate_ready": False, "created": False, "reason": "invalid_shell_fact_data"}
    parent_execution_id = coerce_optional_text(shell_fact_data.get("parent_execution_id"))
    command_id = coerce_optional_text(shell_fact_data.get("command_id"))
    status = coerce_optional_text(shell_fact_data.get("status"))
    if not all((parent_execution_id, command_id, status)):
        return {
            "candidate_ready": False,
            "created": False,
            "reason": "missing_parent_execution_or_command_id",
        }
    if parent_execution_id != str(getattr(parent_state, "execution_id", "") or ""):
        return {"candidate_ready": False, "created": False, "reason": "parent_execution_mismatch"}
    if not is_terminal_execution_status(getattr(parent_state, "status", None)):
        return {"candidate_ready": False, "created": False, "reason": "parent_not_terminal"}
    if is_explicit_user_stop(getattr(parent_state, "error_info", None)):
        return {"candidate_ready": False, "created": False, "reason": "parent_stopped_by_user"}

    parent_session_id = _coerce_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = _coerce_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = _coerce_uuid(getattr(parent_state, "user_id", None))
    if not all((parent_session_id, parent_ai_id, parent_user_id)):
        return {
            "candidate_ready": False,
            "created": False,
            "reason": "missing_parent_identity_for_continuation",
        }

    continuation_execution_id = build_shell_background_task_continuation_execution_id(
        parent_execution_id=parent_execution_id,
        command_id=command_id,
        status=status,
    )
    # Lineage root before the worker session (same order as spawn/resume) when
    # the terminal parent is itself a subagent worker.
    await lock_worker_lineage_root_scope(db, parent_state=parent_state)
    await lock_session_continuation_scope(
        db,
        user_id=parent_user_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
    )
    existing_state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    if existing_state is not None:
        existing_status = (coerce_optional_text(getattr(existing_state, "status", None)) or "").lower()
        if existing_status not in {"", "pending"}:
            return {
                "candidate_ready": False,
                "created": False,
                "reason": "already_exists",
                "execution_id": continuation_execution_id,
                "state": existing_state,
            }
        repaired = not bool(get_session_continuation_admission(existing_state))
        if repaired:
            existing_state.input_data = mark_session_continuation_candidate(
                existing_state.input_data
                if isinstance(getattr(existing_state, "input_data", None), dict)
                else {},
                source=SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            )
            flush = getattr(db, "flush", None)
            if callable(flush):
                await flush()
        return {
            "candidate_ready": True,
            "created": False,
            "repaired": repaired,
            "reason": "existing_candidate",
            "execution_id": continuation_execution_id,
            "state": existing_state,
        }

    input_data = mark_session_continuation_candidate(
        build_shell_background_task_continuation_input(
            parent_state=parent_state,
            shell_fact_data=shell_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        source=SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
    )
    worker_locator = None
    try:
        worker_admission = await admit_worker_continuation(db, parent_state=parent_state, input_data=input_data)
    except WorkerContinuationRefused as exc:
        return await _record_worker_deferral(
            db,
            parent_state=parent_state,
            refusal=exc,
            shell_fact_data=shell_fact_data,
            continuation_execution_id=continuation_execution_id,
        )
    if worker_admission is not None:
        input_data = worker_admission.input_data
        worker_locator = worker_admission.parent_snapshot_session_id
    continuation_state = await crud_execution_state.create_execution_state(
        db=db,
        execution_id=continuation_execution_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
        user_id=parent_user_id,
        input_data=input_data,
        parent_snapshot_session_id=worker_locator,
    )
    return {
        "candidate_ready": True,
        "created": True,
        "repaired": False,
        "reason": "candidate_created",
        "execution_id": continuation_execution_id,
        "state": continuation_state,
    }


def _get_existing_continuation_id(shell_fact_data: dict[str, Any]) -> UUID | None:
    meta = shell_fact_data.get("snapshot") if isinstance(shell_fact_data, dict) else None
    snapshot = meta if isinstance(meta, dict) else {}
    return _coerce_uuid(snapshot.get("terminal_parent_shell_task_continuation_execution_id"))


async def _record_worker_deferral(
    db: Any,
    *,
    parent_state: Any,
    refusal: WorkerContinuationRefused,
    shell_fact_data: dict[str, Any],
    continuation_execution_id: UUID,
) -> dict[str, Any]:
    from kait_os_main.services.execution.subagent_worker_continuation import record_worker_continuation_deferral

    fact_kind = (
        SHELL_OUTPUT_MATCH_FACT_EVENT_TYPE
        if shell_fact_data.get("event_type") == SHELL_OUTPUT_MATCH_INNER_EVENT_TYPE
        else SHELL_BACKGROUND_TASK_FACT_EVENT_TYPE
    )
    snapshot = shell_fact_data.get("snapshot")
    return await record_worker_continuation_deferral(
        db,
        parent_state=parent_state,
        refusal=refusal,
        fact_kind=fact_kind,
        task_snapshot=snapshot if isinstance(snapshot, dict) else shell_fact_data,
        tool_context={
            "execution_id": str(getattr(parent_state, "execution_id", "") or ""),
            "tool_call_id": shell_fact_data.get("tool_call_id"),
            "processor_id": shell_fact_data.get("processor_id"),
        },
        continuation_execution_id=continuation_execution_id,
    )


async def _append_shell_fact(
    *,
    parent_state: Any,
    fact_event_type: str,
    shell_fact_data: dict[str, Any],
    idempotency_key: str,
) -> None:
    await append_execution_event_isolated(
        execution_id=str(getattr(parent_state, "execution_id", "") or ""),
        event_type=fact_event_type,
        data=shell_fact_data,
        session_id=getattr(parent_state, "session_id", None),
        ai_instance_id=getattr(parent_state, "ai_instance_id", None),
        user_id=getattr(parent_state, "user_id", None),
        source="shell_background_task",
        idempotency_key=idempotency_key,
        transition_reason="journal_append_reignition",
    )


async def _mark_continuation_enqueued(
    *,
    db: Any,
    command_snapshot: dict[str, Any],
    continuation_execution_id: UUID,
) -> None:
    command_snapshot["terminal_parent_shell_task_continuation_execution_id"] = str(continuation_execution_id)
    command_snapshot["terminal_parent_shell_task_continuation_enqueued_at"] = datetime.now(UTC).isoformat()
    flush = getattr(db, "flush", None)
    if callable(flush):
        await flush()


async def _load_parent_state(db: Any, parent_uuid: UUID, *, refresh: bool = False) -> Any:
    statement = select(ExecutionState).where(ExecutionState.execution_id == parent_uuid)
    if refresh:
        statement = statement.execution_options(populate_existing=True)
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def _resolve_parent(
    db: Any,
    *,
    command_id: str | None,
    tool_context: dict[str, Any] | None,
) -> tuple[Any, UUID, dict[str, Any]] | dict[str, Any]:
    metadata = tool_context if isinstance(tool_context, dict) else {}
    parent_execution_id = _extract_parent_execution_id(metadata)
    if not parent_execution_id or not command_id:
        return {"scheduled": False, "reason": "missing_parent_execution_or_command_id"}
    try:
        parent_uuid = UUID(parent_execution_id)
    except (TypeError, ValueError):
        return {"scheduled": False, "reason": "invalid_parent_execution_id"}
    parent_state = await _load_parent_state(db, parent_uuid)
    if parent_state is None:
        return {"scheduled": False, "reason": "parent_execution_not_found"}
    return parent_state, parent_uuid, metadata


async def _enqueue_admitted_continuation(
    db: Any,
    *,
    state: Any,
    continuation_execution_id: UUID,
    reason_prefix: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Admit and publish one continuation; return ``(deferred_result, enqueued)``."""

    decision = await admit_session_continuation(db, state=state)
    commit = getattr(db, "commit", None)
    if callable(commit):
        await commit()
    if decision.state == ADMISSION_STATE_SUPPRESSED:
        return {
            "scheduled": False,
            "reason": f"{reason_prefix}_suppressed",
            "execution_id": str(continuation_execution_id),
            "admission_state": decision.state,
        }, False
    if not decision.should_enqueue:
        return {
            "scheduled": True,
            "reason": f"{reason_prefix}_deferred",
            "execution_id": str(continuation_execution_id),
            "admission_state": decision.state,
            "blocking_execution_id": (
                str(decision.blocking_execution_id) if decision.blocking_execution_id is not None else None
            ),
        }, False
    claim_token = decision.publication_claim_token
    claim_generation = decision.publication_process_generation
    if claim_token is None or claim_generation is None:
        raise RuntimeError("shell continuation queue publication is missing its durable claim")
    try:
        await enqueue_graph_execution(str(continuation_execution_id))
    except Exception as exc:
        await mark_session_continuation_enqueue_result(
            db,
            execution_id=continuation_execution_id,
            claim_token=claim_token,
            process_generation=claim_generation,
            error=exc,
        )
        if callable(commit):
            await commit()
        raise
    await mark_session_continuation_enqueue_result(
        db,
        execution_id=continuation_execution_id,
        claim_token=claim_token,
        process_generation=claim_generation,
        error=None,
    )
    return None, True


async def _deliver_shell_fact(
    db: Any,
    *,
    parent_state: Any,
    parent_uuid: UUID,
    fact_event_type: str,
    shell_fact_data: dict[str, Any],
    idempotency_key: str,
    continuation_execution_id: UUID,
    reason_subject: str,
    command_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    """Journal one shell fact on its parent and wake that parent.

    A running parent is woken by the journal fact itself (the recursion loop
    settles it into model context). A terminal parent gets one deterministic
    same-session continuation keyed by ``continuation_execution_id``.
    ``command_snapshot`` carries the terminal fact's enqueue marker; match
    facts pass ``None`` because their continuation id is already unique per
    notification.
    """

    await _append_shell_fact(
        parent_state=parent_state,
        fact_event_type=fact_event_type,
        shell_fact_data=shell_fact_data,
        idempotency_key=idempotency_key,
    )
    await wait_for_pending_execution_journal_signal_flushes(timeout=1.0)

    parent_state = await _load_parent_state(db, parent_uuid, refresh=True)
    if parent_state is None:
        return {"scheduled": False, "reason": "parent_execution_not_found_after_fact_commit"}

    if not is_terminal_execution_status(coerce_optional_text(getattr(parent_state, "status", None))):
        return {
            "scheduled": False,
            "reason": "parent_not_terminal_journal_wake_only",
            "fact_event_type": fact_event_type,
        }
    # The shell fact is still journaled above, so nothing is lost. What must not
    # happen is starting a NEW parent turn once the user has stopped: a long
    # shell command finishing minutes later would otherwise re-open a
    # conversation the user deliberately closed.
    if is_explicit_user_stop(getattr(parent_state, "error_info", None)):
        return {
            "scheduled": False,
            "reason": "parent_stopped_by_user",
            "fact_event_type": fact_event_type,
        }

    if command_snapshot is not None:
        existing_marker = _get_existing_continuation_id(shell_fact_data)
        if existing_marker is not None:
            return {"scheduled": False, "reason": "already_marked", "execution_id": str(existing_marker)}

    parent_session_id = _coerce_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = _coerce_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = _coerce_uuid(getattr(parent_state, "user_id", None))
    if not all([parent_session_id, parent_ai_id, parent_user_id]):
        return {"scheduled": False, "reason": "missing_parent_identity_for_continuation"}

    # Lineage root before the worker session (same order as spawn/resume) when
    # the terminal parent is itself a subagent worker.
    await lock_worker_lineage_root_scope(db, parent_state=parent_state)
    await lock_session_continuation_scope(
        db,
        user_id=parent_user_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
    )
    commit = getattr(db, "commit", None)

    async def mark_enqueued() -> None:
        if command_snapshot is not None:
            await _mark_continuation_enqueued(
                db=db,
                command_snapshot=command_snapshot,
                continuation_execution_id=continuation_execution_id,
            )
        if callable(commit):
            await commit()

    existing_state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    if existing_state is not None:
        existing_status = (coerce_optional_text(getattr(existing_state, "status", None)) or "").lower()
        if existing_status not in {"", "pending"}:
            return {"scheduled": False, "reason": "already_exists", "execution_id": str(continuation_execution_id)}
        existing_state.input_data = mark_session_continuation_candidate(
            existing_state.input_data if isinstance(getattr(existing_state, "input_data", None), dict) else {},
            source=SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
        )
        deferred, _ = await _enqueue_admitted_continuation(
            db,
            state=existing_state,
            continuation_execution_id=continuation_execution_id,
            reason_prefix=f"existing_terminal_parent_{reason_subject}_continuation",
        )
        if deferred is not None:
            return deferred
        await mark_enqueued()
        return {
            "scheduled": True,
            "reason": f"existing_terminal_parent_{reason_subject}_continuation_enqueued",
            "execution_id": str(continuation_execution_id),
        }

    input_data = mark_session_continuation_candidate(
        build_shell_background_task_continuation_input(
            parent_state=parent_state,
            shell_fact_data=shell_fact_data,
            continuation_execution_id=continuation_execution_id,
        ),
        source=SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
    )
    worker_locator = None
    try:
        worker_admission = await admit_worker_continuation(db, parent_state=parent_state, input_data=input_data)
    except WorkerContinuationRefused as exc:
        return await _record_worker_deferral(
            db,
            parent_state=parent_state,
            refusal=exc,
            shell_fact_data=shell_fact_data,
            continuation_execution_id=continuation_execution_id,
        )
    if worker_admission is not None:
        input_data = worker_admission.input_data
        worker_locator = worker_admission.parent_snapshot_session_id
    continuation_state = await crud_execution_state.create_execution_state(
        db=db,
        execution_id=continuation_execution_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
        user_id=parent_user_id,
        input_data=input_data,
        parent_snapshot_session_id=worker_locator,
    )
    deferred, _ = await _enqueue_admitted_continuation(
        db,
        state=continuation_state,
        continuation_execution_id=continuation_execution_id,
        reason_prefix=f"terminal_parent_{reason_subject}_continuation",
    )
    if deferred is not None:
        return deferred
    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            source=SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE,
            execution_id=continuation_execution_id,
            owner_profile_id=parent_ai_id,
        )
    except Exception as exc:
        logger.debug("[ShellBackgroundTaskContinuation] failed to publish state snapshot: %s", exc)

    await mark_enqueued()
    return {
        "scheduled": True,
        "reason": f"terminal_parent_{reason_subject}_continuation_enqueued",
        "execution_id": str(continuation_execution_id),
        "events_url": f"/api/execution/events/{continuation_execution_id}",
        "status_url": f"/api/execution/status/{continuation_execution_id}",
    }


async def emit_shell_background_task_terminal_notification(
    *,
    command_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Durable shell background terminal notification entry point for background monitors.

    Background monitors can outlive the request-scoped DB session. This wrapper
    deliberately opens a fresh session and delegates all wake/fact ownership to
    the existing execution journal / continuation machinery.
    """

    async with db_runtime.AsyncSessionLocal() as db:
        result = await schedule_shell_background_task_terminal_continuation(
            db=db,
            command_snapshot=command_snapshot,
            tool_context=tool_context,
        )
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
    return result


async def schedule_shell_background_task_terminal_continuation(
    *,
    db: Any,
    command_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Append one shell task fact and auto-wake a terminal parent execution when needed.

    Running parents are woken by the journal fact itself. If the parent execution
    already ended, this creates one deterministic same-session continuation.
    """

    if not isinstance(command_snapshot, dict):
        return {"scheduled": False, "reason": "invalid_command_snapshot"}
    command_id = coerce_optional_text(command_snapshot.get("command_id"))
    resolved = await _resolve_parent(db, command_id=command_id, tool_context=tool_context)
    if isinstance(resolved, dict):
        return resolved
    parent_state, parent_uuid, metadata = resolved
    parent_execution_id = str(parent_uuid)

    status = coerce_optional_text(command_snapshot.get("status")) or "unknown"
    idempotency_key = f"shell_background_task:{command_id}:{status}"
    shell_fact_data = _build_shell_fact_data(
        snapshot=command_snapshot,
        parent_execution_id=parent_execution_id,
        parent_tool_call_id=_extract_parent_tool_call_id(metadata),
        parent_processor_id=coerce_optional_text(metadata.get("processor_id")),
        idempotency_key=idempotency_key,
    )
    return await _deliver_shell_fact(
        db,
        parent_state=parent_state,
        parent_uuid=parent_uuid,
        fact_event_type=SHELL_BACKGROUND_TASK_FACT_EVENT_TYPE,
        shell_fact_data=shell_fact_data,
        idempotency_key=idempotency_key,
        continuation_execution_id=build_shell_background_task_continuation_execution_id(
            parent_execution_id=parent_execution_id,
            command_id=command_id,
            status=status,
        ),
        reason_subject="shell_task",
        command_snapshot=command_snapshot,
    )


async def emit_shell_output_match_notification(
    *,
    match_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Durable entry point for one coalesced ``notify_pattern`` match batch."""

    async with db_runtime.AsyncSessionLocal() as db:
        result = await schedule_shell_output_match_notification(
            db=db,
            match_snapshot=match_snapshot,
            tool_context=tool_context,
        )
        commit = getattr(db, "commit", None)
        if callable(commit):
            await commit()
    return result


async def schedule_shell_output_match_notification(
    *,
    db: Any,
    match_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Append one ``shell_output_match`` fact and wake its parent like a terminal fact."""

    if not isinstance(match_snapshot, dict):
        return {"scheduled": False, "reason": "invalid_match_snapshot"}
    command_id = coerce_optional_text(match_snapshot.get("command_id"))
    notification_seq = coerce_optional_text(match_snapshot.get("notification_seq"))
    if not notification_seq:
        return {"scheduled": False, "reason": "missing_notification_seq"}
    resolved = await _resolve_parent(db, command_id=command_id, tool_context=tool_context)
    if isinstance(resolved, dict):
        return resolved
    parent_state, parent_uuid, metadata = resolved
    parent_execution_id = str(parent_uuid)

    idempotency_key = f"{SHELL_OUTPUT_MATCH_FACT_EVENT_TYPE}:{command_id}:{notification_seq}"
    match_fact_data = _build_shell_output_match_fact_data(
        match_snapshot=match_snapshot,
        parent_execution_id=parent_execution_id,
        parent_tool_call_id=_extract_parent_tool_call_id(metadata),
        parent_processor_id=coerce_optional_text(metadata.get("processor_id")),
        idempotency_key=idempotency_key,
    )
    return await _deliver_shell_fact(
        db,
        parent_state=parent_state,
        parent_uuid=parent_uuid,
        fact_event_type=SHELL_OUTPUT_MATCH_FACT_EVENT_TYPE,
        shell_fact_data=match_fact_data,
        idempotency_key=idempotency_key,
        continuation_execution_id=build_shell_output_match_continuation_execution_id(
            parent_execution_id=parent_execution_id,
            command_id=command_id,
            notification_seq=notification_seq,
        ),
        reason_subject="shell_output_match",
        command_snapshot=None,
    )


__all__ = [
    "SHELL_BACKGROUND_TASK_CONTINUATION_METADATA_KEY",
    "SHELL_BACKGROUND_TASK_CONTINUATION_SOURCE",
    "SHELL_BACKGROUND_TASK_FACT_EVENT_TYPE",
    "SHELL_OUTPUT_MATCH_FACT_EVENT_TYPE",
    "SHELL_OUTPUT_MATCH_INNER_EVENT_TYPE",
    "build_shell_background_task_continuation_execution_id",
    "build_shell_background_task_continuation_input",
    "build_shell_output_match_continuation_execution_id",
    "create_shell_background_task_continuation_candidate_from_committed_fact",
    "emit_shell_background_task_terminal_notification",
    "emit_shell_output_match_notification",
    "schedule_shell_background_task_terminal_continuation",
    "schedule_shell_output_match_notification",
]
