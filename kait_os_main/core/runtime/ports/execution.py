from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .contracts import RequestExecutionLogPort
from .keys import (
    BOUND_EXECUTION_PROCESS_IDENTITY_RESOLVER,
    COMPACTION_SUMMARY_FACT_APPENDER,
    COMPACTION_SUMMARY_MESSAGE_PROJECTOR,
    EXECUTION_HISTORY_JOURNAL_RECOVERY,
    EXECUTION_INPUT_DATA_MUTATOR,
    EXECUTION_JOURNAL_APPEND,
    EXECUTION_JOURNAL_APPEND_BATCH_ISOLATED,
    EXECUTION_JOURNAL_APPEND_ISOLATED,
    EXECUTION_JOURNAL_READ_PAGE,
    EXECUTION_PENDING_INPUT_CONSUMER,
    EXECUTION_PENDING_INPUT_LIST_EXTRACTOR,
    EXECUTION_PENDING_INPUT_REVISION_EXTRACTOR,
    EXECUTION_PENDING_INPUT_RUNTIME_SNAPSHOT_PUBLISHER,
    EXECUTION_PENDING_INPUT_SNAPSHOT,
    EXECUTION_RESTART_HISTORY_SOURCE_RESOLVER,
    BROWSER_AUTH_RECEIPT_CONSUMER,
    BROWSER_AUTH_RESUME_LOADER,
    PARK_RECEIPT_CONSUMER,
    PARK_RESUME_LOADER,
    RECURSION_HITL_RESUME_CONSUMER_VERIFIER,
    RECURSION_HITL_RESUME_SIDE_EFFECT_FENCER,
    RECURSION_HITL_STRUCTURED_RESUME_SCHEMA,
    REQUEST_EXECUTION_LOG,
    TOOL_BACKGROUND_TASK_TERMINAL_NOTIFIER,
    TOOL_DB_SERIALIZATION_POLICY,
)

COMPACTION_FACT_EVENT_TYPE = "compaction_fact"


def create_request_execution_log(
    *,
    session_id: str,
    user_id: str | None,
    max_log_summary_length: int | None = None,
) -> RequestExecutionLogPort:
    provider = require_provider(REQUEST_EXECUTION_LOG)
    return provider(
        session_id=session_id,
        user_id=user_id,
        max_log_summary_length=max_log_summary_length,
    )


def should_require_db_serialization(
    *,
    manual: dict[str, Any] | None,
    tool_args: dict[str, Any] | None = None,
) -> bool:
    provider = require_provider(TOOL_DB_SERIALIZATION_POLICY)
    return bool(
        provider(
            manual=manual,
            tool_args=tool_args,
        )
    )


async def augment_session_history_with_journal_recovery(
    db: Any,
    *,
    session_id: Any,
    history_rows: list[dict[str, Any]],
    execution_ids: list[str] | None = None,
    limit: int = 3,
    require_personal_binding: bool = False,
) -> list[dict[str, Any]]:
    provider = require_provider(EXECUTION_HISTORY_JOURNAL_RECOVERY)
    return await provider(
        db,
        session_id=session_id,
        history_rows=history_rows,
        execution_ids=execution_ids,
        limit=limit,
        require_personal_binding=require_personal_binding,
    )


async def resolve_restart_history_source_execution_id(
    db: Any,
    *,
    current_execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
) -> str | None:
    provider = require_provider(EXECUTION_RESTART_HISTORY_SOURCE_RESOLVER)
    return await provider(
        db,
        current_execution_id=current_execution_id,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )


async def append_execution_journal_event(
    db: Any,
    *,
    execution_id: Any,
    event_type: str,
    data: dict[str, Any] | None = None,
    session_id: Any = None,
    ai_instance_id: Any = None,
    user_id: Any = None,
    turn_id: Any = None,
    stream_id: str | None = None,
    source: str | None = None,
    seq: int | None = None,
    idempotency_key: str | None = None,
    created_at: Any = None,
    transition_reason: Any = None,
):
    provider = require_provider(EXECUTION_JOURNAL_APPEND)
    return await provider(
        db,
        execution_id=execution_id,
        event_type=event_type,
        data=data,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        stream_id=stream_id,
        source=source,
        seq=seq,
        idempotency_key=idempotency_key,
        created_at=created_at,
        transition_reason=transition_reason,
    )


async def append_execution_journal_event_isolated(
    *,
    execution_id: Any,
    event_type: str,
    data: dict[str, Any] | None = None,
    session_id: Any = None,
    ai_instance_id: Any = None,
    user_id: Any = None,
    turn_id: Any = None,
    stream_id: str | None = None,
    source: str | None = None,
    seq: int | None = None,
    idempotency_key: str | None = None,
    created_at: Any = None,
    transition_reason: Any = None,
) -> Any | None:
    provider = require_provider(EXECUTION_JOURNAL_APPEND_ISOLATED)
    return await provider(
        execution_id=execution_id,
        event_type=event_type,
        data=data,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        stream_id=stream_id,
        source=source,
        seq=seq,
        idempotency_key=idempotency_key,
        created_at=created_at,
        transition_reason=transition_reason,
    )


async def consume_execution_pending_input_injection_state(
    execution_id: Any,
    expected_payload: dict[str, Any] | None = None,
) -> int:
    provider = require_provider(EXECUTION_PENDING_INPUT_CONSUMER)
    if expected_payload is None:
        return await provider(execution_id)
    return await provider(execution_id, expected_payload=expected_payload)


def extract_execution_pending_input_injections(run_cache: Any) -> list[dict[str, Any]]:
    provider = require_provider(EXECUTION_PENDING_INPUT_LIST_EXTRACTOR)
    return provider(run_cache)


def extract_execution_pending_input_injection_revision(run_cache: Any) -> int:
    provider = require_provider(EXECUTION_PENDING_INPUT_REVISION_EXTRACTOR)
    return int(provider(run_cache) or 0)


async def load_execution_pending_input_snapshot(execution_id: Any) -> dict[str, Any]:
    provider = require_provider(EXECUTION_PENDING_INPUT_SNAPSHOT)
    snapshot = await provider(execution_id)
    return snapshot if isinstance(snapshot, dict) else {"revision": 0, "pending_input_injections": []}


async def publish_execution_pending_input_runtime_snapshot(
    execution_id: Any,
    *,
    source: str,
) -> bool:
    provider = require_provider(EXECUTION_PENDING_INPUT_RUNTIME_SNAPSHOT_PUBLISHER)
    return await provider(
        execution_id,
        source=source,
    )


async def append_execution_journal_events_isolated(*, events: list[dict[str, Any]]):
    provider = require_provider(EXECUTION_JOURNAL_APPEND_BATCH_ISOLATED)
    return await provider(events=events)


async def read_execution_journal_page(
    *,
    execution_id: Any,
    after_seq: int = 0,
    limit: int = 500,
    tail_window: bool = False,
    idempotency_key: str | None = None,
) -> list[dict[str, Any]]:
    provider = require_provider(EXECUTION_JOURNAL_READ_PAGE)
    kwargs = {
        "execution_id": execution_id,
        "after_seq": after_seq,
        "limit": limit,
        "tail_window": tail_window,
    }
    if idempotency_key is not None:
        kwargs["idempotency_key"] = idempotency_key
    return await provider(**kwargs)


async def emit_tool_background_task_terminal_notification(
    *,
    task_snapshot: dict[str, Any],
    tool_context: dict[str, Any] | None,
    receipt_db: Any = None,
) -> dict[str, Any]:
    """With receipt_db, only record a no-wake settlement in the caller's transaction."""
    provider = require_provider(TOOL_BACKGROUND_TASK_TERMINAL_NOTIFIER)
    if receipt_db is not None:
        return await provider(task_snapshot=task_snapshot, tool_context=tool_context, receipt_db=receipt_db)
    return await provider(task_snapshot=task_snapshot, tool_context=tool_context)


async def mutate_execution_input_data_for_user(
    db: Any,
    *,
    execution_id: Any,
    user_id: Any,
    mutate: Any,
    parent_scope_locked_session_id: Any = None,
) -> bool | None:
    """Delegate an execution input-data mutation to its service-layer owner."""

    return await require_provider(EXECUTION_INPUT_DATA_MUTATOR)(
        db,
        execution_id=execution_id,
        user_id=user_id,
        mutate=mutate,
        parent_scope_locked_session_id=parent_scope_locked_session_id,
    )


def get_bound_execution_process_identity() -> Any | None:
    return require_provider(BOUND_EXECUTION_PROCESS_IDENTITY_RESOLVER)()


def get_recursion_hitl_structured_resume_schema() -> str:
    value = require_provider(RECURSION_HITL_STRUCTURED_RESUME_SCHEMA)()
    return str(value or "")


async def consume_browser_auth_receipt(resume: Any, **kwargs: Any) -> None:
    await require_provider(BROWSER_AUTH_RECEIPT_CONSUMER)(resume, **kwargs)


async def load_browser_auth_resume(**kwargs: Any) -> Any:
    return await require_provider(BROWSER_AUTH_RESUME_LOADER)(**kwargs)


async def consume_park_receipt(resume: Any, **kwargs: Any) -> None:
    await require_provider(PARK_RECEIPT_CONSUMER)(resume, **kwargs)


async def load_park_resume(**kwargs: Any) -> Any:
    return await require_provider(PARK_RESUME_LOADER)(**kwargs)

async def verify_structured_recursion_hitl_resume_consumer(**kwargs: Any) -> Any:
    return await require_provider(RECURSION_HITL_RESUME_CONSUMER_VERIFIER)(**kwargs)


async def fence_structured_recursion_hitl_resume_side_effect(**kwargs: Any) -> None:
    await require_provider(RECURSION_HITL_RESUME_SIDE_EFFECT_FENCER)(**kwargs)


async def project_compaction_summary_message(
    *,
    db_session: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    user_message: Any,
    metadata: dict[str, Any] | None,
    snapshot_id: str,
) -> Any | None:
    return await require_provider(COMPACTION_SUMMARY_MESSAGE_PROJECTOR)(
        db_session=db_session,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        user_message=user_message,
        metadata=metadata,
        snapshot_id=snapshot_id,
    )


async def append_compaction_summary_fact(
    *,
    db_session: Any,
    execution_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    summary_text: str,
    original_user_prompt: str | None,
    preserved_state: dict[str, Any] | None,
    origin_request: Any = None,
    snapshot_id: str,
    cutoff_message_order: int,
    mode: str,
    trigger_reason: str | None,
    created_at: Any,
    active_prompt_compaction_count: int | None = None,
    generation_diagnostics: dict[str, Any] | None = None,
    turn_id: Any | None = None,
    source: str = "session_compaction",
) -> bool:
    return await require_provider(COMPACTION_SUMMARY_FACT_APPENDER)(
        db_session=db_session,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        summary_text=summary_text,
        original_user_prompt=original_user_prompt,
        preserved_state=preserved_state,
        origin_request=origin_request,
        snapshot_id=snapshot_id,
        cutoff_message_order=cutoff_message_order,
        mode=mode,
        trigger_reason=trigger_reason,
        created_at=created_at,
        active_prompt_compaction_count=active_prompt_compaction_count,
        generation_diagnostics=generation_diagnostics,
        turn_id=turn_id,
        source=source,
    )
