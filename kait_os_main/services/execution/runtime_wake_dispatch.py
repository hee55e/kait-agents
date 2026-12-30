from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.core.common.events import InternalEventType
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.execution.backend_resolver import ExecutionBackend, resolve_execution_backend
from kait_os_main.core.execution.input_injection_registry import (
    PendingInputIdentityConflictError,
    PendingInputQueueFullError,
    prepare_execution_input_injection_projection,
    release_execution_input_injection_projection,
)
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution.actor_input_transition_barrier import (
    PersonalSteeringAfterTerminal,
    commit_actor_input_command,
    project_actor_input_command_envelope,
    read_personal_steering_retry,
)
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableTransitionConflict,
    DurableTransitionVerificationRequired,
)
from kait_os_main.services.execution.pending_input_runtime_state import (
    PendingInputIdentityConflictError as DurablePendingInputIdentityConflictError,
)

RUNTIME_WAKE_CONFIG_KEY = "runtime_wake"
RUNTIME_WAKE_MODE_EXISTING_EXECUTION = "existing_execution"
RUNTIME_WAKE_FALLBACK_NEW_EXECUTION = "new_execution"
RUNTIME_WAKE_FALLBACK_FAIL_CLOSED = "fail_closed"
RUNTIME_WAKE_TARGET_SESSION_ACTIVE = "session_active_execution"

# Live input admission (recursion input injection) puts only ``user_message``
# into the running model context; ``attachments`` are journaled but never
# materialized for the model. Callers must not report such a delivery as
# success, so non-empty attachments are rejected unless a caller explicitly
# keeps the legacy record-only behavior.
LIVE_INPUT_ATTACHMENTS_POLICY_REJECT = "reject"
LIVE_INPUT_ATTACHMENTS_POLICY_RECORD_ONLY = "record_only"
LIVE_INPUT_ATTACHMENTS_UNSUPPORTED_REASON = "live_input_attachments_unsupported"


@dataclass(frozen=True)
class ExistingExecutionWakeRequest:
    enabled: bool
    execution_id: UUID | None = None
    target: str | None = None
    fallback: str = RUNTIME_WAKE_FALLBACK_NEW_EXECUTION
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True)
class ExistingExecutionWakeTarget:
    accepted: bool
    reason: str
    execution_id: UUID | None = None
    state: ExecutionState | None = None
    fallback: str = RUNTIME_WAKE_FALLBACK_NEW_EXECUTION

    @property
    def should_fail_closed(self) -> bool:
        return self.fallback == RUNTIME_WAKE_FALLBACK_FAIL_CLOSED


@dataclass(frozen=True)
class ExistingExecutionWakeDispatchResult:
    accepted: bool
    reason: str
    execution_id: UUID
    pending_count: int = 0
    backend: str | None = None


def _as_mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _normalize_fallback(value: Any) -> str:
    fallback = str(value or "").strip().lower()
    if fallback in {RUNTIME_WAKE_FALLBACK_NEW_EXECUTION, RUNTIME_WAKE_FALLBACK_FAIL_CLOSED}:
        return fallback
    return RUNTIME_WAKE_FALLBACK_NEW_EXECUTION


def _normalize_target(value: Any) -> str | None:
    target = str(value or "").strip().lower().replace("-", "_")
    if target in {
        RUNTIME_WAKE_TARGET_SESSION_ACTIVE,
        "session_active",
        "active_session",
        "active_session_execution",
        "current_session_active",
        "current_session_execution",
    }:
        return RUNTIME_WAKE_TARGET_SESSION_ACTIVE
    return None


def resolve_existing_execution_wake_request(
    *,
    trigger_config: dict[str, Any] | None,
    payload: dict[str, object] | None,
) -> ExistingExecutionWakeRequest:
    """Resolve explicit existing-execution wake request.

    Runtime wake targeting is opt-in only. Top-level payload execution ids are
    intentionally ignored to avoid accidental target hijacking; the trigger must
    declare `runtime_wake.mode=existing_execution`.
    """

    trigger_runtime_wake = _as_mapping(_as_mapping(trigger_config).get(RUNTIME_WAKE_CONFIG_KEY))
    payload_runtime_wake = _as_mapping(_as_mapping(payload).get(RUNTIME_WAKE_CONFIG_KEY))
    mode = str(trigger_runtime_wake.get("mode") or "").strip().lower()
    if mode != RUNTIME_WAKE_MODE_EXISTING_EXECUTION:
        return ExistingExecutionWakeRequest(enabled=False)

    execution_id = coerce_uuid(
        trigger_runtime_wake.get("execution_id")
        or trigger_runtime_wake.get("target_execution_id")
        or payload_runtime_wake.get("execution_id")
        or payload_runtime_wake.get("target_execution_id")
    )
    target = _normalize_target(
        trigger_runtime_wake.get("target")
        or trigger_runtime_wake.get("target_scope")
        or trigger_runtime_wake.get("target_execution")
    )
    if execution_id is None:
        return ExistingExecutionWakeRequest(
            enabled=True,
            execution_id=None,
            target=target,
            fallback=_normalize_fallback(trigger_runtime_wake.get("fallback")),
            metadata=payload_runtime_wake or trigger_runtime_wake,
        )

    return ExistingExecutionWakeRequest(
        enabled=True,
        execution_id=execution_id,
        target=target,
        fallback=_normalize_fallback(trigger_runtime_wake.get("fallback")),
        metadata=payload_runtime_wake or trigger_runtime_wake,
    )


async def validate_existing_execution_wake_target(
    db: Any,
    *,
    request: ExistingExecutionWakeRequest,
    expected_user_id: UUID,
    expected_ai_instance_id: UUID,
    expected_session_id: UUID | None = None,
) -> ExistingExecutionWakeTarget:
    if not request.enabled:
        return ExistingExecutionWakeTarget(
            accepted=False,
            reason="runtime_wake_not_enabled",
            fallback=request.fallback,
        )
    if request.execution_id is None:
        if request.target != RUNTIME_WAKE_TARGET_SESSION_ACTIVE:
            return ExistingExecutionWakeTarget(
                accepted=False,
                reason="missing_target_execution_id",
                fallback=request.fallback,
            )
        if expected_session_id is None:
            return ExistingExecutionWakeTarget(
                accepted=False,
                reason="missing_session_id_for_session_active_target",
                fallback=request.fallback,
            )
        active_states = await crud_execution_state.get_active_executions_for_session(
            db,
            session_id=expected_session_id,
            user_id=expected_user_id,
        )
        matching_states = [
            state
            for state in active_states
            if getattr(state, "ai_instance_id", None) == expected_ai_instance_id
            and getattr(state, "status", None) == ExecutionStatus.RUNNING
        ]
        if not matching_states:
            return ExistingExecutionWakeTarget(
                accepted=False,
                reason="target_session_execution_not_running",
                fallback=request.fallback,
            )
        if len(matching_states) > 1:
            return ExistingExecutionWakeTarget(
                accepted=False,
                reason="ambiguous_active_session_executions",
                fallback=request.fallback,
            )
        state = matching_states[0]
        execution_id = getattr(state, "execution_id", None)
        return ExistingExecutionWakeTarget(
            accepted=True,
            reason="accepted",
            execution_id=execution_id,
            state=state,
            fallback=request.fallback,
        )

    state = await crud_execution_state.get_execution_state_for_user(db, request.execution_id, expected_user_id)
    if state is None:
        return ExistingExecutionWakeTarget(
            accepted=False,
            reason="target_execution_not_found",
            execution_id=request.execution_id,
            fallback=request.fallback,
        )
    if getattr(state, "ai_instance_id", None) != expected_ai_instance_id:
        return ExistingExecutionWakeTarget(
            accepted=False,
            reason="target_ai_instance_mismatch",
            execution_id=request.execution_id,
            state=state,
            fallback=request.fallback,
        )
    if expected_session_id is not None and getattr(state, "session_id", None) != expected_session_id:
        return ExistingExecutionWakeTarget(
            accepted=False,
            reason="target_session_mismatch",
            execution_id=request.execution_id,
            state=state,
            fallback=request.fallback,
        )
    if getattr(state, "status", None) != ExecutionStatus.RUNNING:
        return ExistingExecutionWakeTarget(
            accepted=False,
            reason="target_execution_not_running",
            execution_id=request.execution_id,
            state=state,
            fallback=request.fallback,
        )

    return ExistingExecutionWakeTarget(
        accepted=True,
        reason="accepted",
        execution_id=request.execution_id,
        state=state,
        fallback=request.fallback,
    )


def _normalize_authenticated_owner_input_metadata(
    metadata: dict[str, Any] | None,
    *,
    owner_user_id: UUID | str,
) -> dict[str, Any]:
    """Bind authenticated direct-input authority instead of trusting client metadata."""
    owner_id = str(owner_user_id).strip()
    normalized = dict(metadata) if isinstance(metadata, dict) else {}
    normalized["origin"] = "ui"
    normalized["actor"] = {
        "kind": "owner_user",
        "id": owner_id,
        "account_id": owner_id,
        "origin": "human_input",
    }
    return normalized


async def read_closed_owner_steering_attempt(
    *, db: Any, state: ExecutionState, owner_user_id: UUID,
    user_message: Any, metadata: dict[str, Any] | None,
) -> str | None:
    return await read_personal_steering_retry(
        db=db, state=state, owner_user_id=owner_user_id,
        payload={
            "user_message": user_message, "attachments": [],
            "metadata": _normalize_authenticated_owner_input_metadata(metadata, owner_user_id=owner_user_id),
        },
    )

async def dispatch_existing_execution_input_wake(
    *,
    execution_id: UUID,
    user_message: Any,
    attachments: list | None = None,
    metadata: dict[str, Any] | None = None,
    source: str = "runtime_wake_dispatch",
    owner_user_id: UUID | str | None = None,
    attachments_policy: str = LIVE_INPUT_ATTACHMENTS_POLICY_REJECT,
) -> ExistingExecutionWakeDispatchResult:
    backend = resolve_execution_backend()
    if attachments and attachments_policy != LIVE_INPUT_ATTACHMENTS_POLICY_RECORD_ONLY:
        # Fail closed before any durable/pending write: nothing was delivered.
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason=LIVE_INPUT_ATTACHMENTS_UNSUPPORTED_REASON,
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    normalized_metadata = (
        _normalize_authenticated_owner_input_metadata(
            metadata,
            owner_user_id=owner_user_id,
        )
        if owner_user_id is not None
        else (dict(metadata) if isinstance(metadata, dict) else {})
    )
    payload = {
        "user_message": user_message,
        "attachments": attachments or [],
        "metadata": normalized_metadata,
    }
    execution_id_str = str(execution_id)
    local_preparation = None
    try:
        if backend == ExecutionBackend.LOCAL:
            local_preparation = prepare_execution_input_injection_projection(
                execution_id_str,
                payload,
            )
        envelope = await commit_actor_input_command(
            execution_id=execution_id,
            payload=payload,
            projection_source=source,
        )
        if backend == ExecutionBackend.LOCAL:
            pending_count = await project_actor_input_command_envelope(
                execution_id,
                envelope,
                local_preparation=local_preparation,
            )
        else:
            bus = get_event_bus()
            async with bus:
                await bus.publish(
                    execution_id_str,
                    {
                        "event": InternalEventType.INPUT_INJECTION_REQUEST.value,
                        "data": envelope,
                    },
                )
            pending_count = 1
    except PendingInputQueueFullError:
        release_execution_input_injection_projection(execution_id_str, local_preparation)
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason="pending_input_queue_full",
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    except (PendingInputIdentityConflictError, DurablePendingInputIdentityConflictError):
        release_execution_input_injection_projection(execution_id_str, local_preparation)
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason="pending_input_identity_conflict",
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    except PersonalSteeringAfterTerminal as exc:
        release_execution_input_injection_projection(execution_id_str, local_preparation)
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason=exc.reason,
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    except DurableTransitionConflict:
        release_execution_input_injection_projection(execution_id_str, local_preparation)
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason="actor_input_command_conflict",
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    except DurableTransitionVerificationRequired:
        release_execution_input_injection_projection(execution_id_str, local_preparation)
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason="actor_input_command_verification_required",
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    except Exception:
        release_execution_input_injection_projection(execution_id_str, local_preparation)
        return ExistingExecutionWakeDispatchResult(
            accepted=False,
            reason="input_injection_delivery_failed",
            execution_id=execution_id,
            pending_count=0,
            backend=backend.value,
        )
    return ExistingExecutionWakeDispatchResult(
        accepted=True,
        reason="queued",
        execution_id=execution_id,
        pending_count=pending_count,
        backend=backend.value,
    )


__all__ = [
    "ExistingExecutionWakeDispatchResult",
    "ExistingExecutionWakeRequest",
    "ExistingExecutionWakeTarget",
    "LIVE_INPUT_ATTACHMENTS_POLICY_RECORD_ONLY",
    "LIVE_INPUT_ATTACHMENTS_POLICY_REJECT",
    "LIVE_INPUT_ATTACHMENTS_UNSUPPORTED_REASON",
    "RUNTIME_WAKE_CONFIG_KEY",
    "RUNTIME_WAKE_FALLBACK_FAIL_CLOSED",
    "RUNTIME_WAKE_FALLBACK_NEW_EXECUTION",
    "RUNTIME_WAKE_MODE_EXISTING_EXECUTION",
    "RUNTIME_WAKE_TARGET_SESSION_ACTIVE",
    "dispatch_existing_execution_input_wake",
    "resolve_existing_execution_wake_request",
    "validate_existing_execution_wake_target",
]
