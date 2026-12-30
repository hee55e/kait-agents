"""Recursion-side durable history and worker-fact reconciliation.

Owner sentence: this module owns how already-observed durable journal facts and
rebuilt/persisted history reconcile into runner messages, recursion occurrences,
and parent worker-fact delivery state. RuntimeWakeJournalObserver remains the
owner of subscription, cursor, and catch-up mechanics.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar, cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.crud.execution.crud_execution_state import get_execution_state_for_user
from kait_os_main.core.context.sensor_events import resolve_context_sensor_filter_names
from kait_os_main.core.execution.delegation_events import JOURNAL_EVENT_TYPE_WORKER_FACT
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE as TOOL_BACKGROUND_TASK_JOURNAL_EVENT_TYPE,
)
from kait_os_main.core.execution.delegation_obligation import (
    delegation_parent_worker_fact_delivered,
    delegation_result_manually_consumed,
    mark_delegation_parent_completion_report_applied_for_user,
)
from kait_os_main.core.execution.delegation_observability import (
    build_delegate_obs_context,
    emit_delegate_obs,
)
from kait_os_main.schemas.context_keys import (
    CONTEXT_SENSOR_DIRTY_FILTERS,
    PIPELINE_STATE_RUN_CACHE,
)
from kait_os_main.schemas.message import Message

from .continuity_capsule_runtime import apply_continuity_evidence_delta_to_messages
from .input_injection_coordinator import InputAdmissionCycle, RecursionExecutionIdentity
from .state import RecursionState
from .tool_execution_messages import add_tool_result_to_messages
from .worker_fact_identity import (
    message_matches_worker_fact_identity,
    worker_fact_identity,
    worker_fact_ticket_id,
)

# Preserve the historical executor logger category after moving implementation.
_SHELL_BACKGROUND_TASK_EVENT_TYPE = "shell_background_task"
_SHELL_OUTPUT_MATCH_EVENT_TYPE = "shell_output_match"
_SHELL_BACKGROUND_FACT_EVENT_TYPES = frozenset({_SHELL_BACKGROUND_TASK_EVENT_TYPE, _SHELL_OUTPUT_MATCH_EVENT_TYPE})
_BACKGROUND_TASK_FACT_EVENT_TYPES = frozenset({TOOL_BACKGROUND_TASK_JOURNAL_EVENT_TYPE, *_SHELL_BACKGROUND_FACT_EVENT_TYPES})

logger = logging.getLogger(f"{__package__}.loop_iteration_executor")


def message_has_tool_call_id(message: Any, tool_call_id: str) -> bool:
    if not tool_call_id:
        return False
    for tool_call in getattr(message, "tool_calls", None) or []:
        if not isinstance(tool_call, dict):
            continue
        candidate = str(
            tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id") or ""
        ).strip()
        if candidate == tool_call_id:
            return True
    return False


def message_list_has_tool_call_reference(messages: list[Any], tool_call_id: str) -> bool:
    if not tool_call_id:
        return False
    for message in messages:
        if (
            getattr(message, "role", None) == "tool"
            and str(getattr(message, "tool_call_id", "") or "").strip() == tool_call_id
        ):
            return True
        if message_has_tool_call_id(message, tool_call_id):
            return True
    return False


class HistoryCycle(InputAdmissionCycle, Protocol):
    group_id: str


HistoryCycleT = TypeVar("HistoryCycleT", bound=HistoryCycle)
HistoryCycleContraT = TypeVar("HistoryCycleContraT", bound=HistoryCycle, contravariant=True)


@dataclass(frozen=True)
class WorkerActorInput:
    data: dict[str, object]
    tool_call_id: str
    content: object
    user_id: str | None


class AdmitWorkerActor(Protocol[HistoryCycleContraT]):
    async def __call__(self, *, request: WorkerActorInput, cycle: HistoryCycleContraT | None) -> None: ...


@dataclass(frozen=True)
class ProcessorDbPhase:
    processor: Any
    mixin_unit_of_work: Any

    @property
    def available(self) -> bool:
        unit_of_work = self.mixin_unit_of_work
        if unit_of_work is None:
            unit_of_work = getattr(self.processor, "unit_of_work", None)
        return bool(getattr(self.processor, "db", None) is not None or callable(getattr(unit_of_work, "open", None)))

    @asynccontextmanager
    async def __call__(self, purpose: str) -> AsyncIterator[AsyncSession | None]:
        processor_db = getattr(self.processor, "db", None)
        if processor_db is not None:
            yield processor_db
            return
        unit_of_work = self.mixin_unit_of_work
        if unit_of_work is None:
            unit_of_work = getattr(self.processor, "unit_of_work", None)
        open_phase = getattr(unit_of_work, "open", None)
        if not callable(open_phase):
            yield None
            return
        async with open_phase(purpose) as phase_db:
            yield phase_db


def coerce_history_uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value not in (None, "") else None
    except Exception:
        return None


@dataclass(frozen=True)
class ContextRebuildRequest:
    processor: Any
    pipeline_state: dict[str, Any] | None
    session_id: str | None
    ai_instance_id: str | None
    user_id: str | None
    context_manager: Any
    system_prompt: object
    input_text: str
    multimodal_content: Any
    llm_instance_config: dict[str, Any] | None


@dataclass(frozen=True)
class HistoryRefreshDiagnostic:
    reason: str
    messages: list[Message]
    initial_msg_count: int
    extra: dict[str, Any]


@dataclass(frozen=True)
class HistoryRefreshOutcome:
    applied: bool = False
    initial_msg_count: int | None = None
    diagnostics: tuple[HistoryRefreshDiagnostic, ...] = ()


@dataclass(frozen=True)
class JournalApplyOutcome:
    applied: bool = False
    delivery_marker_persisted: bool = False


class DurableHistoryWorkerFactReconciler:
    """Own shared history reconciliation and delivery state, not its controller."""

    def __init__(self, *, messages: list[Message], recursion_state: RecursionState, db_phase: ProcessorDbPhase) -> None:
        self.messages = messages
        self.recursion_state = recursion_state
        self.db_phase = db_phase

    def seed_worker_fact_runner_messages_from_active_context(
        self,
        *,
        messages_for_llm: list[Any],
        tool_call_id: str,
    ) -> bool:
        runner_messages = self.messages
        if not isinstance(runner_messages, list) or not isinstance(messages_for_llm, list):
            return False
        if messages_for_llm is runner_messages:
            return False
        if len(messages_for_llm) <= len(runner_messages):
            return False
        if not message_list_has_tool_call_reference(messages_for_llm, tool_call_id):
            return False

        runner_messages[:] = list(messages_for_llm)
        update_message_count = getattr(self.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(runner_messages))
        return True

    def worker_fact_replay_already_applied(self, *, data: dict[str, Any], tool_call_id: str) -> bool:
        identity = worker_fact_identity(data=data, tool_call_id=tool_call_id)
        if not identity.get("tool_call_id"):
            return False
        return any(message_matches_worker_fact_identity(message, identity=identity) for message in self.messages or [])

    async def worker_fact_delivery_already_recorded(self, *, data: dict[str, Any], user_id: str | None) -> bool:
        """Durable half of the replay guard.

        The in-memory scan above only sees the CURRENT runner's message list. A
        worker result re-delivered into a different runner (continuation, wake,
        restart) has nothing to compare against there, so the same result lands
        in the conversation twice. The delivery marker on the worker ticket
        survives those boundaries, so it is consulted whenever it is reachable.
        Unreachable DB or missing ticket identity degrades to the in-memory
        check rather than blocking delivery: a missed duplicate is recoverable,
        a dropped worker result is not.
        """

        ticket_id = coerce_history_uuid(worker_fact_ticket_id(data=data))
        user_id_uuid = coerce_history_uuid(user_id)
        if ticket_id is None or user_id_uuid is None:
            return False
        try:
            async with self.db_phase("processor.recursion_worker_fact_delivery_read") as processor_db:
                if processor_db is None:
                    return False
                state = await get_execution_state_for_user(processor_db, ticket_id, user_id_uuid)
                if state is not None and isinstance(processor_db, AsyncSession):
                    # The fetch claim may have committed through another session;
                    # an identity-map hit is not fresh delivery authority.
                    await processor_db.refresh(state, attribute_names=["input_data"])
        except Exception:
            logger.debug(
                "[WorkerFact] durable delivery-marker read failed for ticket=%s",
                ticket_id,
                exc_info=True,
            )
            return False
        if state is None:
            return False
        input_data = getattr(state, "input_data", None)
        # Publication can precede a manual fetch while this wake is buffered
        # behind active generation/tool settlement. Fetch consumption is also
        # authoritative: never re-admit its body as a fresh actor input.
        return (
            delegation_parent_worker_fact_delivered(input_data)
            or delegation_result_manually_consumed(input_data)
        )

    async def mark_worker_fact_delivery_applied(
        self,
        *,
        data: dict[str, Any],
        obs_context: dict[str, Any],
        replacement_mode: str,
        user_id: str | None,
    ) -> bool:
        ticket_id = coerce_history_uuid(worker_fact_ticket_id(data=data))
        user_id_uuid = coerce_history_uuid(user_id)
        has_processor_db = self.db_phase.available
        if ticket_id is None or user_id_uuid is None:
            # Silent here meant the durable replay guard could stay empty forever
            # with nothing in the logs to say why, which is how the same worker
            # result reached one conversation twice.
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.parent_worker_fact.delivery_marker_persist_miss",
                obs_context,
                replacement_mode=replacement_mode,
                miss_reason="missing_marker_prerequisites",
                has_processor_db=has_processor_db,
                has_ticket_id=ticket_id is not None,
                has_user_id=user_id_uuid is not None,
            )
            return False
        try:
            async with self.db_phase("processor.recursion_worker_fact_delivery_mark") as processor_db:
                if processor_db is None:
                    emit_delegate_obs(
                        logger,
                        "warning",
                        "delegate.parent_worker_fact.delivery_marker_persist_miss",
                        obs_context,
                        replacement_mode=replacement_mode,
                        miss_reason="missing_marker_prerequisites",
                        has_processor_db=False,
                        has_ticket_id=True,
                        has_user_id=True,
                    )
                    return False
                marker = await mark_delegation_parent_completion_report_applied_for_user(
                    db=processor_db,
                    ticket_id=ticket_id,
                    user_id=user_id_uuid,
                    commit=True,
                )
        except Exception as exc:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.parent_worker_fact.delivery_marker_persist_miss",
                obs_context,
                replacement_mode=replacement_mode,
                miss_reason="persist_exception",
                error=str(exc),
            )
            return False
        if marker is None:
            return False
        emit_delegate_obs(
            logger,
            "info",
            "delegate.parent_worker_fact.delivery_marker_persisted",
            obs_context,
            replacement_mode=replacement_mode,
            marker=marker.get("marker"),
        )
        return True

    def _tool_background_task_fact_identity(self, data: dict[str, object], *, event_type: str) -> str:
        if event_type in _SHELL_BACKGROUND_FACT_EVENT_TYPES:
            # Shell facts are keyed by command: one per status for terminal
            # facts, one per notification for notify_pattern match facts.
            return ":".join(
                (
                    event_type,
                    str(data.get("command_id") or ""),
                    str(data.get("notification_seq") or data.get("status") or ""),
                    str(data.get("tool_call_id") or ""),
                )
            )
        return ":".join(
            (
                str(data.get("tool_name") or ""),
                str(data.get("tool_task_id") or ""),
                str(data.get("status") or ""),
                str(data.get("tool_call_id") or ""),
            )
        )

    @staticmethod
    def _background_task_fact_prompt(data: dict[str, object], *, event_type: str) -> tuple[str, str, str]:
        """Return ``(content, message_source, inner_event_type)`` for one background fact."""
        if event_type == _SHELL_OUTPUT_MATCH_EVENT_TYPE:
            from kait_os_main.core.execution.shell_task_prompt import build_shell_output_match_user_message

            return build_shell_output_match_user_message(match_fact_data=dict(data)), "shell_output_match", "shell_output_match"
        if event_type == _SHELL_BACKGROUND_TASK_EVENT_TYPE:
            from kait_os_main.core.execution.shell_task_prompt import (
                build_shell_background_task_continuation_user_message,
            )

            return (
                build_shell_background_task_continuation_user_message(shell_fact_data=dict(data)),
                "shell_background_task_terminal",
                "shell_background_terminal",
            )
        from kait_os_main.core.execution.tool_background_task_prompt import (
            build_tool_background_task_continuation_user_message,
        )

        return (
            build_tool_background_task_continuation_user_message(task_fact_data=dict(data)),
            "tool_background_task_terminal",
            "tool_background_terminal",
        )

    async def _apply_tool_background_task_fact(
        self,
        *,
        data: dict[str, object],
        event_type: str,
        tool_call_id: str,
        messages_for_llm: list[Any],
        cycle: HistoryCycleT | None,
        close_tool_phase: Callable[..., AsyncIterator[Any]],
        identity: RecursionExecutionIdentity | None = None,
        initial_msg_count: int = 0,
        admit_actor_input: Callable[..., Any] | None = None,
    ) -> JournalApplyOutcome:
        """Settle a background tool or shell fact into the live loop.

        The parent already holds a ``tool`` message for ``tool_call_id`` (the
        background ack), so the result cannot be appended as a second tool
        result for the same id. It is delivered exactly like the terminal
        parent continuation does: as a model-context user message carrying the
        compact result SSOT. Idempotent per fact identity.
        """
        fact_identity = self._tool_background_task_fact_identity(data, event_type=event_type)
        for message in self.messages:
            metadata = getattr(message, "metadata", None)
            if not isinstance(metadata, dict):
                continue
            applied = metadata.get("tool_background_task_fact")
            if isinstance(applied, dict) and applied.get("identity") == fact_identity:
                return JournalApplyOutcome()

        content, message_source, inner_event_type = self._background_task_fact_prompt(data, event_type=event_type)
        # A terminal background fact is a new model-context boundary, not a
        # result for the provider's newly settled batch. Preserve actual/virtual
        # results and close undispatched calls before crossing that boundary,
        # using the same tool-phase owner as worker-fact admission. Replay above
        # is a true no-op and must never interrupt another current batch.
        if cycle is not None:
            async for _event in close_tool_phase(cycle, steering_preview=content):
                pass
        message = Message(
            role="user",
            content=content,
            metadata={
                "source": message_source,
                "event_type": inner_event_type,
                "is_meta": True,
                "visibility": "model_context",
                "user_visible_projection": False,
                "runtime_internal": True,
                "input_injection_owner": "tool_background_task_journal_fact",
                # This fact is a model-context continuation, not a human turn
                # boundary. The shared admission normalizer would otherwise
                # setdefault this to True (it only skips synthetic ingress it can
                # recognise from an actor block), and an owner boundary here would
                # slice the turn at a row the human never wrote. An actor block is
                # not an option either: the replay converter prepends
                # `[history_actor kind=...]` to any user row carrying one, which
                # rewrites the 632-char payload and breaks the live hash.
                "durable_owner_input_boundary": False,
                "tool_background_task_fact": {
                    "identity": fact_identity,
                    "tool_name": data.get("tool_name"),
                    "tool_task_id": data.get("tool_task_id") or data.get("command_id"),
                    "status": data.get("status"),
                    "tool_call_id": tool_call_id,
                    "result_ssot": data.get("result_ssot"),
                },
            },
        )
        if admit_actor_input is not None and identity is not None:
            # Durable parity with the steering and worker-fact admission paths: flush
            # the completed tail first, then persist this model-context row. Without
            # the row the next turn replays a shorter history and every token after
            # the injection point becomes a cold read.
            await admit_actor_input(
                injected_user_message=message.content,
                injected_metadata=message.metadata,
                cycle=cycle,
                identity=identity,
                initial_msg_count=initial_msg_count,
            )
            messages_for_llm[:] = list(self.messages)
            return JournalApplyOutcome(applied=True)
        self.messages.append(message)
        messages_for_llm[:] = list(self.messages)
        return JournalApplyOutcome(applied=True)

    async def apply_journal_signal(
        self,
        signal_data: dict[str, Any],
        messages_for_llm: list[Any],
        *,
        cycle: HistoryCycleT | None = None,
        identity: RecursionExecutionIdentity,
        provider: str,
        pipeline_state: dict[str, Any] | None,
        admit_worker_actor: AdmitWorkerActor[HistoryCycleT],
        close_tool_phase: Callable[..., AsyncIterator[Any]],
        initial_msg_count: int = 0,
        admit_actor_input: Callable[..., Any] | None = None,
    ) -> JournalApplyOutcome:
        payload = signal_data.get("payload") if isinstance(signal_data.get("payload"), dict) else {}
        data = cast(dict[str, object], payload.get("data") if isinstance(payload.get("data"), dict) else {})
        obs_context = build_delegate_obs_context(
            {
                "ticket_id": data.get("worker_execution_id") or data.get("ticket_id"),
                "child_execution_id": data.get("worker_execution_id") or data.get("ticket_id"),
                "parent_tool_call_id": data.get("tool_call_id") or data.get("tool_use_id"),
                "parent_processor_id": data.get("processor_id"),
                "session_id": identity["session_id"],
            },
            stage="parent_resume",
        )
        tool_call_id = str(data.get("tool_call_id") or data.get("tool_use_id") or "").strip()
        if not tool_call_id:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.parent_worker_fact.tool_result_apply_miss",
                obs_context,
                miss_reason="missing_tool_call_id",
                signal_event_type=str(signal_data.get("event_type") or "").strip().lower() or None,
            )
            return JournalApplyOutcome()

        signal_event_type = str(signal_data.get("event_type") or "").strip().lower()
        if signal_event_type in _BACKGROUND_TASK_FACT_EVENT_TYPES:
            return await self._apply_tool_background_task_fact(
                data=data,
                event_type=signal_event_type,
                tool_call_id=tool_call_id,
                messages_for_llm=messages_for_llm,
                cycle=cycle,
                close_tool_phase=close_tool_phase,
                identity=identity,
                initial_msg_count=initial_msg_count,
                admit_actor_input=admit_actor_input,
            )
        if signal_event_type == JOURNAL_EVENT_TYPE_WORKER_FACT:
            self.seed_worker_fact_runner_messages_from_active_context(
                messages_for_llm=messages_for_llm,
                tool_call_id=tool_call_id,
            )
        if signal_event_type != JOURNAL_EVENT_TYPE_WORKER_FACT and any(
            getattr(message, "role", None) == "tool"
            and str(getattr(message, "tool_call_id", "") or "").strip() == tool_call_id
            for message in self.messages
        ):
            emit_delegate_obs(
                logger,
                "debug",
                "delegate.parent_worker_fact.tool_result_apply_miss",
                obs_context,
                miss_reason="duplicate_non_worker_fact_tool_result",
                signal_event_type=signal_event_type,
                tool_call_id=tool_call_id,
            )
            return JournalApplyOutcome()

        if signal_event_type == JOURNAL_EVENT_TYPE_WORKER_FACT:
            replay_miss_reason: str | None = None
            if self.worker_fact_replay_already_applied(data=data, tool_call_id=tool_call_id):
                replay_miss_reason = "duplicate_worker_fact_replay"
            elif await self.worker_fact_delivery_already_recorded(data=data, user_id=identity["user_id"]):
                # Same result, different runner: the in-memory scan above cannot
                # see the earlier delivery, but the ticket's durable marker can.
                replay_miss_reason = "duplicate_worker_fact_delivery_marker"
            if replay_miss_reason:
                if replay_miss_reason == "duplicate_worker_fact_replay":
                    await self.mark_worker_fact_delivery_applied(
                        data=data,
                        obs_context=obs_context,
                        replacement_mode="reconcile_durable_worker_fact_actor_input",
                        user_id=identity["user_id"],
                    )
                emit_delegate_obs(
                    logger,
                    "debug",
                    "delegate.parent_worker_fact.tool_result_apply_miss",
                    obs_context,
                    miss_reason=replay_miss_reason,
                    signal_event_type=signal_event_type,
                    tool_call_id=tool_call_id,
                )
                return JournalApplyOutcome()

        tool_name = str(data.get("tool_name") or "").strip() or None
        tool_result_content = data.get("result")
        if tool_result_content is None and "output" in data:
            tool_result_content = data.get("output")
        if tool_result_content is None and "content" in data:
            tool_result_content = data.get("content")
        if tool_result_content is None:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.parent_worker_fact.tool_result_apply_miss",
                obs_context,
                miss_reason="missing_content",
                signal_event_type=signal_event_type,
                tool_call_id=tool_call_id,
            )
            return JournalApplyOutcome()

        if signal_event_type == JOURNAL_EVENT_TYPE_WORKER_FACT:
            await admit_worker_actor(
                request=WorkerActorInput(data, tool_call_id, tool_result_content, identity["user_id"]),
                cycle=cycle,
            )
            messages_for_llm[:] = list(self.messages)
            marker_applied = await self.mark_worker_fact_delivery_applied(
                data=data,
                obs_context=obs_context,
                replacement_mode="append_worker_fact_continuation_input",
                user_id=identity["user_id"],
            )
            if marker_applied:
                apply_continuity_evidence_delta_to_messages(
                    pipeline_state=pipeline_state,
                    messages=self.messages,
                    explicit_execution_id=identity["execution_id"],
                    kind="worker_fact",
                    identity=worker_fact_identity(data=data, tool_call_id=tool_call_id),
                    content=tool_result_content,
                    metadata={
                        "worker_fact_admitted": True,
                        "delivery_marker_persisted": True,
                        "worker_status": data.get("worker_status") or data.get("status"),
                    },
                )
                messages_for_llm[:] = list(self.messages)
            emit_delegate_obs(
                logger,
                "info",
                "delegate.parent_worker_fact.continuation_input_applied",
                obs_context,
                signal_event_type=signal_event_type,
                tool_call_id=tool_call_id,
                replacement_mode="append_worker_fact_continuation_input",
                tool_name=tool_name,
            )
            return JournalApplyOutcome(applied=True, delivery_marker_persisted=marker_applied)

        is_error = signal_event_type == "tool_error"
        tool_error_metadata: dict[str, object] | None = None
        if is_error:
            tool_error_metadata = {}
            if data.get("error_payload") is not None:
                tool_error_metadata["error"] = data.get("error_payload")
            elif data.get("error") is not None or data.get("error_code") is not None:
                tool_error_metadata["error"] = {
                    "message": data.get("error") or tool_result_content,
                    "code": data.get("error_code"),
                }
            if data.get("error_code") is not None:
                tool_error_metadata["error_code"] = data.get("error_code")
            if data.get("invalid_tool_arguments") is not None:
                tool_error_metadata["invalid_tool_arguments"] = data.get("invalid_tool_arguments")
            if not tool_error_metadata:
                tool_error_metadata = None
            elif "is_error_fallback" not in tool_error_metadata:
                tool_error_metadata["is_error_fallback"] = True
        add_tool_result_to_messages(
            self.messages,
            tool_results_batch=[],
            tool_call_id=tool_call_id,
            content=tool_result_content,
            tool_name=tool_name,
            provider=provider,
            is_error=is_error,
            metadata=tool_error_metadata,
            occurrence_group=cycle.group_id if cycle is not None else None,
        )
        update_message_count = getattr(self.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.messages))
        messages_for_llm[:] = list(self.messages)
        emit_delegate_obs(
            logger,
            "info",
            "delegate.parent_worker_fact.tool_result_applied",
            obs_context,
            signal_event_type=signal_event_type,
            tool_call_id=tool_call_id,
            replacement_mode="append_new",
            tool_name=tool_name,
        )
        return JournalApplyOutcome(applied=True)

    async def refresh_persisted_history(
        self,
        messages_for_llm: list[Any],
        *,
        session_id: str | None,
    ) -> HistoryRefreshOutcome:
        session_id_uuid = coerce_history_uuid(session_id)
        if session_id_uuid is None:
            return HistoryRefreshOutcome()

        async with self.db_phase("processor.recursion_history_refresh") as processor_db:
            if processor_db is None:
                return HistoryRefreshOutcome()
            repository = MessageRepository(processor_db)
            persisted_history = await repository.get_session_history(session_id=session_id_uuid, limit=128)
        if not isinstance(persisted_history, list) or not persisted_history:
            return HistoryRefreshOutcome()

        persisted_messages: list[Message] = []
        persisted_orders: set[int] = set()
        for entry in persisted_history:
            if not isinstance(entry, dict):
                continue
            role = str(entry.get("role") or "user").strip().lower() or "user"
            content = entry.get("content", "")
            metadata = entry.get("message_metadata")
            if not isinstance(metadata, dict):
                metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
            metadata = dict(metadata) if isinstance(metadata, dict) else {}
            message_order = entry.get("message_order")
            if isinstance(message_order, int) and "history_message_order" not in metadata:
                metadata["history_message_order"] = message_order
                persisted_orders.add(message_order)
            elif isinstance(metadata.get("history_message_order"), int):
                persisted_orders.add(int(metadata["history_message_order"]))

            if role == "assistant":
                message = Message.assistant(
                    content=content,
                    tool_calls=entry.get("tool_calls"),
                    name=entry.get("name"),
                    metadata=metadata or None,
                )
            elif role == "tool":
                tool_call_id = str(entry.get("tool_call_id") or "").strip()
                if not tool_call_id:
                    continue
                message = Message.tool(
                    content=content,
                    tool_call_id=tool_call_id,
                    name=entry.get("name"),
                    metadata=metadata or None,
                    is_error=bool(entry.get("is_error", False)),
                )
            elif role == "system":
                message = Message.system(content)
                message.metadata = metadata or None
            else:
                message = Message.user(content, name=entry.get("name"))
                message.metadata = metadata or None
            persisted_messages.append(message)

        if not persisted_messages:
            return HistoryRefreshOutcome()

        leading_system_messages: list[Message] = []
        body_start = 0
        while (
            body_start < len(self.messages)
            and str(getattr(self.messages[body_start], "role", "") or "").strip().lower() == "system"
        ):
            leading_system_messages.append(self.messages[body_start])
            body_start += 1

        persisted_body_messages = list(persisted_messages)
        while (
            persisted_body_messages
            and str(getattr(persisted_body_messages[0], "role", "") or "").strip().lower() == "system"
        ):
            persisted_body_messages.pop(0)

        local_suffix: list[Message] = []
        for message in self.messages[body_start:]:
            metadata = getattr(message, "metadata", None)
            history_order = metadata.get("history_message_order") if isinstance(metadata, dict) else None
            if isinstance(history_order, int) and history_order in persisted_orders:
                continue
            local_suffix.append(message)

        self.messages[:] = [*leading_system_messages, *persisted_body_messages, *local_suffix]
        messages_for_llm[:] = list(self.messages)
        initial_msg_count = len(leading_system_messages) + len(persisted_body_messages)
        update_message_count = getattr(self.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.messages))
        return HistoryRefreshOutcome(applied=True, initial_msg_count=initial_msg_count)

    def filter_rebuilt_history_occurrences_from_local_tail(
        self,
        *,
        rebuilt_messages: list[Any],
        tail_messages: list[Any],
        pipeline_state: dict[str, Any] | None,
    ) -> list[Any]:
        """Remove only tail occurrences already present in the rebuilt prefix.

        History identity is occurrence-scoped (`history_message_id`, then
        `history_message_order`). Tool ids are deliberately not used because a
        provider may legally reuse the same tool_call_id in a later local turn.
        """

        rebuilt_history_ids: set[str] = set()
        rebuilt_history_orders: set[int] = set()
        expected_rows_by_group: dict[str, tuple[tuple[str, int], ...]] = {}
        receipt_rows_by_group: dict[str, dict[int, tuple[str, int]]] = {}
        rebuilt_rows_by_group: dict[str, dict[int, tuple[str, int]]] = {}
        rebuilt_identities_by_group: dict[str, set[tuple[str, int]]] = {}
        local_indexes_by_group: dict[str, set[int]] = {}
        conflicting_groups: set[str] = set()

        def _normalize_expected_rows(value: Any) -> tuple[tuple[str, int], ...] | None:
            if not isinstance(value, list) or not value:
                return None
            normalized: list[tuple[str, int]] = []
            identities: set[tuple[str, int]] = set()
            for row in value:
                if not isinstance(row, dict):
                    return None
                message_id = str(row.get("message_id") or "").strip()
                message_order = row.get("message_order")
                if not message_id or not isinstance(message_order, int) or isinstance(message_order, bool):
                    return None
                identity = (message_id, message_order)
                if identity in identities:
                    return None
                identities.add(identity)
                normalized.append(identity)
            return tuple(normalized) if normalized else None

        def _merge_expected_rows(
            occurrence_group: str,
            expected_rows: tuple[tuple[str, int], ...] | None,
        ) -> None:
            if expected_rows is None:
                conflicting_groups.add(occurrence_group)
                return
            existing = expected_rows_by_group.get(occurrence_group)
            if existing is None:
                expected_rows_by_group[occurrence_group] = expected_rows
            elif existing != expected_rows:
                conflicting_groups.add(occurrence_group)

        @staticmethod
        def _is_contiguous_index_mapping(rows: dict[int, tuple[str, int]]) -> bool:
            return bool(rows) and set(rows) == set(range(len(rows)))

        receipt_sources: list[Any] = []
        seen_receipt_objects: set[int] = set()
        if isinstance(pipeline_state, dict):
            for container_key in ("execution_input_data", "input_data"):
                container = pipeline_state.get(container_key)
                if not isinstance(container, dict):
                    continue
                receipts = container.get("recursion_occurrence_receipts")
                if not isinstance(receipts, list):
                    continue
                for receipt in receipts:
                    receipt_object_id = id(receipt)
                    if receipt_object_id in seen_receipt_objects:
                        continue
                    seen_receipt_objects.add(receipt_object_id)
                    receipt_sources.append(receipt)

        for receipt in receipt_sources:
            if not isinstance(receipt, dict) or receipt.get("coverage_verified") is not True:
                continue
            persisted_rows = receipt.get("persisted_rows")
            if not isinstance(persisted_rows, list):
                continue
            rows_by_group: dict[str, dict[int, tuple[str, int]]] = {}
            identities_by_group: dict[str, set[tuple[str, int]]] = {}
            malformed_groups: set[str] = set()
            for row in persisted_rows:
                if not isinstance(row, dict):
                    continue
                occurrence_group = str(row.get("recursion_occurrence_group") or "").strip()
                if not occurrence_group:
                    continue
                occurrence_index = row.get("recursion_occurrence_index")
                message_id = str(row.get("message_id") or "").strip()
                message_order = row.get("message_order")
                if (
                    not isinstance(occurrence_index, int)
                    or isinstance(occurrence_index, bool)
                    or occurrence_index < 0
                    or not message_id
                    or not isinstance(message_order, int)
                    or isinstance(message_order, bool)
                ):
                    malformed_groups.add(occurrence_group)
                    continue
                identity = (message_id, message_order)
                group_rows = rows_by_group.setdefault(occurrence_group, {})
                group_identities = identities_by_group.setdefault(occurrence_group, set())
                if occurrence_index in group_rows or identity in group_identities:
                    malformed_groups.add(occurrence_group)
                    continue
                group_rows[occurrence_index] = identity
                group_identities.add(identity)

            for occurrence_group in malformed_groups:
                conflicting_groups.add(occurrence_group)
            for occurrence_group, group_rows in rows_by_group.items():
                if occurrence_group in malformed_groups or not _is_contiguous_index_mapping(group_rows):
                    conflicting_groups.add(occurrence_group)
                    continue
                receipt_rows = dict(group_rows)
                _merge_expected_rows(
                    occurrence_group,
                    tuple(receipt_rows[index] for index in range(len(receipt_rows))),
                )
                existing_rows = receipt_rows_by_group.get(occurrence_group)
                if existing_rows is None:
                    receipt_rows_by_group[occurrence_group] = receipt_rows
                elif existing_rows != receipt_rows:
                    conflicting_groups.add(occurrence_group)

        for message in rebuilt_messages:
            metadata = getattr(message, "metadata", None)
            if not isinstance(metadata, dict):
                continue
            history_message_id = str(metadata.get("history_message_id") or "").strip()
            if history_message_id:
                rebuilt_history_ids.add(history_message_id)
            history_message_order = metadata.get("history_message_order")
            if isinstance(history_message_order, int) and not isinstance(history_message_order, bool):
                rebuilt_history_orders.add(history_message_order)

            occurrence_group = str(metadata.get("recursion_occurrence_group") or "").strip()
            if not occurrence_group:
                continue
            _merge_expected_rows(
                occurrence_group,
                _normalize_expected_rows(metadata.get("recursion_occurrence_expected_rows")),
            )
            occurrence_index = metadata.get("recursion_occurrence_index")
            if (
                not isinstance(occurrence_index, int)
                or isinstance(occurrence_index, bool)
                or occurrence_index < 0
                or not history_message_id
                or not isinstance(history_message_order, int)
                or isinstance(history_message_order, bool)
            ):
                conflicting_groups.add(occurrence_group)
                continue
            identity = (history_message_id, history_message_order)
            rebuilt_rows = rebuilt_rows_by_group.setdefault(occurrence_group, {})
            rebuilt_identities = rebuilt_identities_by_group.setdefault(occurrence_group, set())
            if occurrence_index in rebuilt_rows or identity in rebuilt_identities:
                conflicting_groups.add(occurrence_group)
                continue
            rebuilt_rows[occurrence_index] = identity
            rebuilt_identities.add(identity)

        for occurrence_group, rebuilt_rows in rebuilt_rows_by_group.items():
            if not _is_contiguous_index_mapping(rebuilt_rows):
                conflicting_groups.add(occurrence_group)

        for message in tail_messages:
            metadata = getattr(message, "metadata", None)
            if not isinstance(metadata, dict):
                continue
            occurrence_group = str(metadata.get("recursion_occurrence_group") or "").strip()
            if not occurrence_group:
                continue
            occurrence_index = metadata.get("recursion_occurrence_index")
            if not isinstance(occurrence_index, int) or isinstance(occurrence_index, bool) or occurrence_index < 0:
                conflicting_groups.add(occurrence_group)
                continue
            local_indexes = local_indexes_by_group.setdefault(occurrence_group, set())
            if occurrence_index in local_indexes:
                conflicting_groups.add(occurrence_group)
                continue
            local_indexes.add(occurrence_index)

        for occurrence_group, local_indexes in local_indexes_by_group.items():
            if local_indexes != set(range(len(local_indexes))):
                conflicting_groups.add(occurrence_group)

        complete_rebuilt_groups: set[str] = set()
        for occurrence_group, expected_rows in expected_rows_by_group.items():
            expected_mapping = {index: identity for index, identity in enumerate(expected_rows)}
            local_indexes = local_indexes_by_group.get(occurrence_group, set())
            local_mapping = {index: expected_mapping[index] for index in local_indexes if index in expected_mapping}
            if (
                occurrence_group not in conflicting_groups
                and receipt_rows_by_group.get(occurrence_group) == expected_mapping
                and rebuilt_rows_by_group.get(occurrence_group) == expected_mapping
                and local_indexes == set(expected_mapping)
                and local_mapping == expected_mapping
            ):
                complete_rebuilt_groups.add(occurrence_group)

        filtered_tail: list[Any] = []
        for message in tail_messages:
            metadata = getattr(message, "metadata", None)
            if not isinstance(metadata, dict):
                filtered_tail.append(message)
                continue
            history_message_id = str(metadata.get("history_message_id") or "").strip()
            if history_message_id and history_message_id in rebuilt_history_ids:
                continue
            history_message_order = metadata.get("history_message_order")
            if isinstance(history_message_order, int) and history_message_order in rebuilt_history_orders:
                continue
            occurrence_group = str(metadata.get("recursion_occurrence_group") or "").strip()
            if occurrence_group and occurrence_group in complete_rebuilt_groups:
                continue
            filtered_tail.append(message)
        return filtered_tail

    async def refresh_context(
        self,
        signal_data: dict[str, Any],
        messages_for_llm: list[Any],
        *,
        request: ContextRebuildRequest,
        initial_msg_count: int,
        invalidate_history_cache: bool = False,
    ) -> HistoryRefreshOutcome:
        from kait_os_main.core.context.provider import get_context_builder_instance

        diagnostics: list[HistoryRefreshDiagnostic] = []
        context_builder = get_context_builder_instance()
        if context_builder is None:
            return HistoryRefreshOutcome()
        pipeline_state = request.pipeline_state
        if not isinstance(pipeline_state, dict):
            return HistoryRefreshOutcome()

        if invalidate_history_cache:
            invalidate_cache = getattr(context_builder, "invalidate_cache", None)
            if callable(invalidate_cache):
                invalidate_cache(pipeline_state=pipeline_state, scope="history")

        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache

        sensor_dirty_filters = {
            str(name or "").strip()
            for name in (run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS) or [])
            if str(name or "").strip()
        }
        sensor_dirty_filters.update(resolve_context_sensor_filter_names(signal_data))
        if sensor_dirty_filters:
            run_cache[CONTEXT_SENSOR_DIRTY_FILTERS] = sorted(sensor_dirty_filters)

        session_id = coerce_history_uuid(request.session_id)
        ai_instance_id = coerce_history_uuid(request.ai_instance_id)
        user_id = coerce_history_uuid(request.user_id)

        diagnostics.append(
            HistoryRefreshDiagnostic(
                reason="before_context_builder_refresh",
                messages=list(self.messages),
                initial_msg_count=initial_msg_count,
                extra={
                    "invalidate_history_cache": invalidate_history_cache,
                    "signal_event_type": signal_data.get("event_type"),
                    "sensor_dirty_filters": sorted(sensor_dirty_filters),
                },
            )
        )

        async with self.db_phase("processor.recursion_context_refresh") as processor_db:
            if processor_db is None:
                return HistoryRefreshOutcome(diagnostics=tuple(diagnostics))
            context_payload = await context_builder.build_context(
                db_session=processor_db,
                processor=request.processor,
                pipeline_state=pipeline_state,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
            )

        context_manager = request.context_manager
        if context_manager is None:
            from kait_os_main.core.execution.processor_types.llm.context import ContextManager

            context_manager = ContextManager()
        llm_config = SimpleNamespace(system_prompt=request.system_prompt)
        input_text = request.input_text
        multimodal_content = request.multimodal_content
        rebuilt_messages, _has_multimodal = context_manager.assemble_messages(
            context_payload=context_payload,
            llm_config=llm_config,
            input_text=input_text,
            multimodal_content=multimodal_content,
            llm_instance_config=request.llm_instance_config,
            request_metadata=pipeline_state.get("request_metadata") if isinstance(pipeline_state, dict) else None,
        )
        diagnostics.append(
            HistoryRefreshDiagnostic(
                reason="after_context_builder_rebuild_before_tail",
                messages=list(rebuilt_messages),
                initial_msg_count=initial_msg_count,
                extra={
                    "rebuilt_message_count": len(rebuilt_messages),
                    "runner_input_text_len_passed_to_assemble": len(str(input_text or "")),
                    "has_multimodal": bool(_has_multimodal),
                },
            )
        )
        if not rebuilt_messages:
            return HistoryRefreshOutcome(diagnostics=tuple(diagnostics))

        refreshed_messages = list(rebuilt_messages)
        tail_messages = list(self.messages[initial_msg_count:]) if initial_msg_count > 0 else []
        tail_messages = self.filter_rebuilt_history_occurrences_from_local_tail(
            rebuilt_messages=list(rebuilt_messages),
            tail_messages=tail_messages,
            pipeline_state=pipeline_state,
        )
        refreshed_messages.extend(tail_messages)
        self.messages[:] = refreshed_messages
        messages_for_llm[:] = list(refreshed_messages)
        # Boundary must stay at the rebuilt PREFIX length (system+history+current
        # user), NOT prefix+tail.  Using len(refreshed_messages) folds the
        # current-turn tail below the boundary, so a SECOND refresh in the same
        # turn recomputes messages[initial_msg_count:] without the earlier
        # round's assistant+tool messages and drops them from the provider array.
        # Mirror the persisted-history sibling (_refresh_messages_from_persisted_history)
        # which keeps the unpersisted tail ABOVE the boundary.
        initial_msg_count = len(rebuilt_messages)
        diagnostics.append(
            HistoryRefreshDiagnostic(
                reason="after_context_builder_refresh_with_tail",
                messages=list(refreshed_messages),
                initial_msg_count=initial_msg_count,
                extra={
                    "rebuilt_message_count": len(rebuilt_messages),
                    "tail_message_count": len(tail_messages),
                    "new_initial_msg_count": initial_msg_count,
                    "tail_swallowed_by_initial_boundary": bool(tail_messages)
                    and initial_msg_count == len(refreshed_messages),
                },
            )
        )
        update_message_count = getattr(self.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.messages))
        return HistoryRefreshOutcome(applied=True, initial_msg_count=initial_msg_count, diagnostics=tuple(diagnostics))
