"""Execution liveness SSOT for stale timeout and heartbeat rules."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from kait_os_main.core.execution.session_continuation_contract import (
    ADMISSION_STATE_RUNNABLE,
    get_session_continuation_admission,
)
from kait_os_main.db_models.execution_state import ExecutionStatus


def _resolve_optional_positive_int_env(env_name: str, *, default: int | None) -> int | None:
    raw_value = os.getenv(env_name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        parsed = int(raw_value.strip())
    except ValueError:
        return default
    if parsed <= 0:
        return None
    return parsed


def _resolve_positive_int_env(env_name: str, *, default: int) -> int:
    raw_value = os.getenv(env_name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        parsed = int(raw_value.strip())
    except ValueError:
        return default
    return parsed if parsed > 0 else default


PENDING_TIMEOUT_MINUTES = _resolve_optional_positive_int_env(
    "KAIT_EXECUTION_PENDING_TIMEOUT_MINUTES",
    default=30,
)
# Heartbeat 기준 stale 수렴 시간. 기본값은 비활성화하고 명시적으로만 켠다.
RUNNING_STALE_TIMEOUT_SECONDS = _resolve_optional_positive_int_env(
    "KAIT_EXECUTION_RUNNING_STALE_TIMEOUT_SECONDS",
    default=None,
)
# Worker 강제 최대 실행 시간도 기본값은 비활성화한다.
WORKER_JOB_TIMEOUT_SECONDS = _resolve_optional_positive_int_env(
    "KAIT_EXECUTION_WORKER_JOB_TIMEOUT_SECONDS",
    default=None,
)
RUNNER_HEARTBEAT_INTERVAL_SECONDS = _resolve_positive_int_env(
    "KAIT_EXECUTION_RUNNER_HEARTBEAT_INTERVAL_SECONDS",
    default=15,
)
# A lease must survive at least three missed heartbeat intervals before a
# successor process may claim it. The default keeps a four-heartbeat margin.
RUNNER_LEASE_TTL_SECONDS = max(
    _resolve_positive_int_env(
        "KAIT_EXECUTION_RUNNER_LEASE_TTL_SECONDS",
        default=RUNNER_HEARTBEAT_INTERVAL_SECONDS * 4,
    ),
    RUNNER_HEARTBEAT_INTERVAL_SECONDS * 3,
)
# Backend-shutdown-interrupted executions are auto-resume candidates only while
# recent; older interruptions require explicit user action to avoid surprising
# resurrections long after the fact.
SHUTDOWN_RESUME_WINDOW_SECONDS = _resolve_positive_int_env(
    "KAIT_EXECUTION_SHUTDOWN_RESUME_WINDOW_SECONDS",
    default=30 * 60,
)
# arq.Worker는 job_timeout=None을 지원하지 않으므로, disabled 상태는 매우 큰 compat timeout으로만 변환한다.
_ARQ_COMPAT_DISABLED_JOB_TIMEOUT_SECONDS = 60 * 60 * 24 * 365 * 10

PENDING_STALE_REASON = "pending_timeout"
RUNNING_STALE_REASON = "running_stale_timeout"

ACTIVE_EXECUTION_STATUSES: frozenset[str] = frozenset(
    {
        ExecutionStatus.PENDING,
        ExecutionStatus.RUNNING,
    }
)


def is_active_execution_status(status: str | None) -> bool:
    if not status:
        return False
    return str(status).lower() in ACTIVE_EXECUTION_STATUSES


# Reasons that mean "a human deliberately stopped this turn", as written by the
# cancel/interrupt surfaces. Continuation schedulers must treat these as a stop
# order, not merely as "the parent reached a terminal state".
_EXPLICIT_USER_STOP_REASONS: frozenset[str] = frozenset(
    {
        "user_cancelled",
        "user_canceled",
        "client_abort",
        "cancelled by user",
        "canceled by user",
        "session interrupted by user",
    }
)
_EXPLICIT_USER_STOP_CATEGORIES: frozenset[str] = frozenset({"hitl"})


def is_explicit_user_stop(error_info: Any) -> bool:
    """True when this execution ended because a person stopped it.

    A terminal parent is not automatically a parent that is *ready for more work*.
    Delegated-worker and background-task results can land long after the user
    pressed stop, and scheduling a continuation for them re-opens a conversation
    the user deliberately closed. Continuation schedulers therefore gate on this
    predicate in addition to terminality.

    Fail-open by design: an unrecognized or absent reason is NOT treated as a
    user stop, so this can only suppress continuations it can positively attribute
    to a person.
    """

    if not isinstance(error_info, dict):
        return False
    if error_info.get("explicit_user_action") is True:
        return True
    category = str(error_info.get("reason_category") or "").strip().lower()
    if category in _EXPLICIT_USER_STOP_CATEGORIES:
        return True
    reason = str(error_info.get("reason") or "").strip().lower()
    return reason in _EXPLICIT_USER_STOP_REASONS


# Who accepted a stop (``error_info.stop_actor.kind``). Every accepted stop keeps
# ``explicit_user_action=True`` ("do not auto-continue this turn"); the actor only
# decides whether an AI may later start the same work again.
STOP_ACTOR_KIND_OWNER = "owner"
STOP_ACTOR_KIND_RESIDENT_AI = "resident_ai"
STOP_ACTOR_KINDS: frozenset[str] = frozenset({STOP_ACTOR_KIND_OWNER, STOP_ACTOR_KIND_RESIDENT_AI})


def explicit_stop_actor(error_info: Any) -> dict[str, Any] | None:
    """The recorded stop actor ``{kind, id, surface, ...}`` of a terminal row, or None.

    None means the row predates actor provenance (or was not stopped); callers that
    must decide "may an AI restart this" treat an unknown actor as the Owner.
    """

    if not isinstance(error_info, dict):
        return None
    actor = error_info.get("stop_actor")
    if not isinstance(actor, dict):
        return None
    kind = str(actor.get("kind") or "").strip().lower()
    if kind not in STOP_ACTOR_KINDS:
        return None
    normalized = dict(actor)
    normalized["kind"] = kind
    return normalized


def is_accepted_stop(error_info: Any) -> bool:
    """True when a person or the delegating AI deliberately stopped this turn.

    Same attribution as :func:`is_explicit_user_stop` except that a HITL approval
    wait (``reason_category='hitl'`` without an accepted stop) is not a stop: the
    turn waits for a decision and may still run. Used where a stop must cancel
    follow-up work (the delegation queue gate), which a pending approval must not.
    """

    if not isinstance(error_info, dict):
        return False
    if error_info.get("explicit_user_action") is True:
        return True
    reason = str(error_info.get("reason") or "").strip().lower()
    return reason in _EXPLICIT_USER_STOP_REASONS


def is_owner_explicit_stop(error_info: Any) -> bool:
    """True when this terminal row must not be restarted by an AI.

    An explicit stop whose recorded actor is the delegating/parent AI is the AI's
    own decision and may be undone by that AI; every other explicit stop (the
    Owner, or a legacy row without actor provenance) is a human decision that an
    AI may not quietly reverse. Only the "may an AI start this work again" gates
    use this; continuation drains keep :func:`is_explicit_user_stop`.
    """

    if not is_explicit_user_stop(error_info):
        return False
    actor = explicit_stop_actor(error_info)
    return actor is None or actor.get("kind") != STOP_ACTOR_KIND_RESIDENT_AI


def is_delegation_caller_cancel(error_info: Any, delegation: Any) -> bool:
    """True when the delegating AI itself stopped this delegated ticket."""

    if not is_explicit_user_stop(error_info):
        return False
    actor = explicit_stop_actor(error_info)
    if actor is None or actor.get("kind") != STOP_ACTOR_KIND_RESIDENT_AI:
        return False
    if not isinstance(delegation, dict):
        return False
    caller_ai_id = str(delegation.get("caller_ai_id") or "").strip().lower()
    actor_id = str(actor.get("id") or "").strip().lower()
    return bool(caller_ai_id) and caller_ai_id == actor_id


def resolve_arq_worker_job_timeout_seconds() -> int:
    if WORKER_JOB_TIMEOUT_SECONDS is not None:
        return WORKER_JOB_TIMEOUT_SECONDS
    return _ARQ_COMPAT_DISABLED_JOB_TIMEOUT_SECONDS


def _as_utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _resolve_pending_timeout_reference(
    *,
    created_at: datetime | None,
    input_data: Any,
) -> datetime | None:
    marker = get_session_continuation_admission(input_data)
    if marker.get("state") != ADMISSION_STATE_RUNNABLE:
        return created_at
    # Deferral is not queue time. Promotion/admission commits before the queue
    # ACK, and re-admission can retain timestamps from a previous publication.
    activations = (
        _as_utc_datetime(marker.get(field))
        for field in ("enqueued_at", "promoted_at", "admitted_at")
    )
    return max((stamp for stamp in activations if stamp is not None), default=created_at)


def resolve_stale_transition(
    *,
    status: str | None,
    created_at: datetime | None,
    started_at: datetime | None,
    updated_at: datetime | None,
    input_data: Any = None,
    now: datetime | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    # SQLite reloads timezone=True columns as naive UTC; compare instants,
    # without mutating persisted timestamps or changing timeout/lease policy.
    now_ts = _as_utc_datetime(now) or datetime.now(UTC)
    normalized_status = str(status or "").strip().lower()

    if normalized_status == ExecutionStatus.PENDING:
        pending_reference = _resolve_pending_timeout_reference(
            created_at=created_at,
            input_data=input_data,
        )
        if (
            PENDING_TIMEOUT_MINUTES is not None
            and (pending_reference := _as_utc_datetime(pending_reference)) is not None
            and pending_reference < now_ts - timedelta(minutes=PENDING_TIMEOUT_MINUTES)
        ):
            return (
                ExecutionStatus.TIMEOUT,
                {
                    "reason": PENDING_STALE_REASON,
                    "detail": f"Pending exceeded {PENDING_TIMEOUT_MINUTES} minutes",
                },
            )
        return None, None

    if normalized_status != ExecutionStatus.RUNNING:
        return None, None

    if RUNNING_STALE_TIMEOUT_SECONDS is None:
        return None, None

    heartbeat_reference = _as_utc_datetime(updated_at or started_at or created_at)
    if heartbeat_reference and heartbeat_reference < now_ts - timedelta(seconds=RUNNING_STALE_TIMEOUT_SECONDS):
        return (
            ExecutionStatus.TIMEOUT,
            {
                "reason": RUNNING_STALE_REASON,
                "detail": f"No heartbeat for {RUNNING_STALE_TIMEOUT_SECONDS} seconds",
            },
        )

    return None, None
