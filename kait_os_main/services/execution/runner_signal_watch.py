"""Execution-scoped control signal subscription and committed-command catch-up.

This consumer owns its bus/subscription contexts and signal projection order.
The execution runner owns the watch task, stream race and terminal lifecycle;
existing transition barriers own durable command verification and projection.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping

from kait_os_main.core.common.events import EventType, InternalEventType
from kait_os_main.core.common.interrupted_policy import BACKEND_SHUTDOWN_REASONS
from kait_os_main.core.execution.input_injection_registry import (
    PendingInputIdentityConflictError,
    PendingInputQueueFullError,
)
from kait_os_main.services.events.event_types import is_terminal_event
from kait_os_main.services.execution.actor_input_transition_barrier import (
    ACTOR_INPUT_COMMAND_EVENT_TYPE,
    load_actor_input_command_envelope_from_journal_signal,
    project_actor_input_command_envelope,
    recover_committed_actor_input_commands,
)
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableTransitionConflict,
    DurableTransitionVerificationRequired,
)
from kait_os_main.services.execution.managed_restart_transition_barrier import (
    MANAGED_RESTART_REQUEST_EVENT_TYPE,
    load_managed_restart_request_from_journal_signal,
    recover_committed_managed_restart_requests,
)
from kait_os_main.services.execution.pending_input_runtime_state import (
    PendingInputIdentityConflictError as DurablePendingInputIdentityConflictError,
)
from kait_os_main.services.execution.process_identity import get_bound_execution_process_identity
from kait_os_main.utils.logger import mask_identifier
from kait_os_main.utils.text_coercion import coerce_optional_text

# Keep the established runner observation channel without importing the runner.
logger = logging.getLogger("kait_os_main.services.execution.execution_runner")

# Shutdown spellings a control owner may send. The set itself lives in the
# interrupted-reason SSOT so a new spelling cannot be visible to one consumer
# and invisible to another.
_BACKEND_SHUTDOWN_CANCEL_REASON_ALIASES = BACKEND_SHUTDOWN_REASONS


def _resolve_cancel_requested_signal(data: object) -> dict[str, str | None]:
    payload = data if isinstance(data, dict) else {}
    raw_reason = coerce_optional_text(payload.get("reason"))
    raw_message = coerce_optional_text(payload.get("message")) or raw_reason

    for key in ("normalized_reason", "reason_code", "code"):
        candidate = coerce_optional_text(payload.get(key))
        if candidate:
            return {"reason": candidate.strip().lower(), "message": raw_message}

    normalized_raw = str(raw_reason or "").strip().lower()
    if normalized_raw in _BACKEND_SHUTDOWN_CANCEL_REASON_ALIASES:
        return {"reason": normalized_raw, "message": raw_message}
    if "backend shutdown" in normalized_raw or "server shutdown" in normalized_raw:
        return {"reason": "backend_shutdown", "message": raw_message}

    # Preserve the historical user-cancel stream persistence reason unless an
    # explicit normalized code is provided by the runtime control owner.
    return {"reason": "cancelled", "message": raw_message}


async def _project_actor_input_runner_event(
    execution_id: str,
    event: Mapping[str, object],
) -> tuple[str, int] | None:
    event_type = event.get("event")
    if event_type == InternalEventType.INPUT_INJECTION_REQUEST.value:
        envelope = event.get("data")
        pending_count = await project_actor_input_command_envelope(
            execution_id,
            envelope if isinstance(envelope, Mapping) else None,
        )
        return InternalEventType.INPUT_INJECTION_REQUEST.value, pending_count

    if event_type != EventType.EXECUTION_JOURNAL_APPEND.value:
        return None
    signal_data = event.get("data")
    if not isinstance(signal_data, Mapping):
        return None
    if str(signal_data.get("event_type") or "").strip() != ACTOR_INPUT_COMMAND_EVENT_TYPE:
        return None
    envelope = await load_actor_input_command_envelope_from_journal_signal(signal_data)
    pending_count = await project_actor_input_command_envelope(
        execution_id,
        envelope,
    )
    return ACTOR_INPUT_COMMAND_EVENT_TYPE, pending_count


async def _load_managed_restart_runner_signal(
    execution_id: str,
    event: Mapping[str, object],
) -> dict[str, object] | None:
    if event.get("event") != EventType.EXECUTION_JOURNAL_APPEND.value:
        return None
    signal_data = event.get("data")
    if not isinstance(signal_data, Mapping):
        return None
    if str(signal_data.get("event_type") or "").strip() != MANAGED_RESTART_REQUEST_EVENT_TYPE:
        return None
    signal = await load_managed_restart_request_from_journal_signal(signal_data)
    request = signal.get("request") if isinstance(signal, Mapping) else None
    if not isinstance(request, Mapping):
        raise DurableTransitionVerificationRequired(
            "managed restart journal signal omitted its request binding"
        )
    target = request.get("target_lease") if isinstance(request.get("target_lease"), Mapping) else {}
    if str(target.get("execution_id") or "").strip() != execution_id:
        raise DurableTransitionVerificationRequired(
            "managed restart journal signal belongs to another execution"
        )
    return dict(signal)


async def wait_for_runner_signal(
    execution_id: str,
    *,
    lease_owner: str | None = None,
    process_generation: str | None = None,
) -> dict[str, object] | None:
    from kait_os_main.services.events.event_bus import get_event_bus

    if not execution_id:
        return None

    if lease_owner is None or process_generation is None:
        bound_identity = get_bound_execution_process_identity()
        if bound_identity is not None:
            lease_owner = lease_owner or bound_identity.lease_owner
            process_generation = (
                process_generation or bound_identity.process_generation
            )

    bus = get_event_bus()
    try:
        async with bus:
            subscription = await bus.open_subscription(execution_id)
            async with subscription:
                managed_signal = await recover_committed_managed_restart_requests(
                    execution_id=execution_id,
                    lease_owner=str(lease_owner or ""),
                    process_generation=str(process_generation or ""),
                )
                if managed_signal is not None:
                    return managed_signal

                try:
                    recovered_count = await recover_committed_actor_input_commands(
                        execution_id=execution_id
                    )
                    if recovered_count > 0:
                        logger.info(
                            "[ExecutionRunner] ACTOR_INPUT_COMMAND catch_up_finished "
                            "execution=%s projected=%s",
                            mask_identifier(execution_id),
                            recovered_count,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "[ExecutionRunner] ACTOR_INPUT_COMMAND catch_up_failed "
                        "execution=%s error=%s",
                        mask_identifier(execution_id),
                        exc,
                    )

                async for event in subscription:
                    event_type = event.get("event")
                    if event_type == "cancel_requested":
                        signal = _resolve_cancel_requested_signal(event.get("data"))
                        logger.info(
                            "[ExecutionRunner] Cancel signal received: %s reason=%s",
                            mask_identifier(execution_id),
                            signal.get("reason"),
                        )
                        return signal

                    managed_signal = await _load_managed_restart_runner_signal(
                        execution_id,
                        event,
                    )
                    if managed_signal is not None:
                        return managed_signal

                    actor_event_kind = None
                    if event_type == InternalEventType.INPUT_INJECTION_REQUEST.value:
                        actor_event_kind = InternalEventType.INPUT_INJECTION_REQUEST.value
                    elif event_type == EventType.EXECUTION_JOURNAL_APPEND.value:
                        signal_data = event.get("data")
                        if (
                            isinstance(signal_data, Mapping)
                            and str(signal_data.get("event_type") or "").strip()
                            == ACTOR_INPUT_COMMAND_EVENT_TYPE
                        ):
                            actor_event_kind = ACTOR_INPUT_COMMAND_EVENT_TYPE

                    if actor_event_kind is not None:
                        logger.info(
                            "[ExecutionRunner] ACTOR_INPUT_COMMAND consume_started "
                            "execution=%s event_type=%s",
                            mask_identifier(execution_id),
                            actor_event_kind,
                        )
                        try:
                            projected = await _project_actor_input_runner_event(
                                execution_id,
                                event,
                            )
                        except asyncio.CancelledError:
                            raise
                        except PendingInputQueueFullError as exc:
                            logger.warning(
                                "[ExecutionRunner] ACTOR_INPUT_COMMAND rejected_queue_full "
                                "execution=%s event_type=%s error=%s",
                                mask_identifier(execution_id),
                                actor_event_kind,
                                exc,
                            )
                            continue
                        except (
                            PendingInputIdentityConflictError,
                            DurablePendingInputIdentityConflictError,
                            DurableTransitionConflict,
                        ) as exc:
                            logger.warning(
                                "[ExecutionRunner] ACTOR_INPUT_COMMAND rejected_conflict "
                                "execution=%s event_type=%s error=%s",
                                mask_identifier(execution_id),
                                actor_event_kind,
                                exc,
                            )
                            continue
                        except (DurableTransitionVerificationRequired, ValueError) as exc:
                            logger.warning(
                                "[ExecutionRunner] ACTOR_INPUT_COMMAND rejected_verification "
                                "execution=%s event_type=%s error=%s",
                                mask_identifier(execution_id),
                                actor_event_kind,
                                exc,
                            )
                            continue
                        except Exception as exc:
                            logger.warning(
                                "[ExecutionRunner] ACTOR_INPUT_COMMAND projection_failed "
                                "execution=%s event_type=%s error=%s",
                                mask_identifier(execution_id),
                                actor_event_kind,
                                exc,
                            )
                            continue
                        if projected is not None:
                            resolved_kind, pending_count = projected
                            logger.info(
                                "[ExecutionRunner] ACTOR_INPUT_COMMAND consume_finished "
                                "execution=%s pending=%s event_type=%s",
                                mask_identifier(execution_id),
                                pending_count,
                                resolved_kind,
                            )
                        continue
                    if is_terminal_event(event_type):
                        return None
    except asyncio.CancelledError:
        raise
    except DurableTransitionVerificationRequired:
        raise
    except Exception as exc:
        logger.warning(
            "[ExecutionRunner] Cancel watcher failed for %s: %s",
            execution_id,
            exc,
        )
    return None

