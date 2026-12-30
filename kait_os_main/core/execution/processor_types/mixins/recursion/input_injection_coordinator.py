"""Actor-input admission and durability owner for recursion runtime.

This module owns the ordered input-injection workflow together with its cohesive
projection, durable receipt, metadata, and pending FIFO state. The controller
provides current identity/boundary inputs and closes its tool phase before admission.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, MutableMapping
from copy import deepcopy
from hashlib import sha256
from typing import Any, NotRequired, Protocol, TypeVar, TypedDict, cast

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import EventType, ensure_event_trace_payload
from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    build_processor_termination_payload,
)
from kait_os_main.core.context.message_timestamps import (
    MESSAGE_TIMING, STEERING_BUBBLE_TIME, TIMESTAMPED_MODEL_HISTORY, normalize_message_time, user_bubble_timestamp,
)
from kait_os_main.core.execution.input_injection_registry import (
    PendingInputSettledByTerminal,
    reserve_next_execution_input_injection,
    acknowledge_reserved_execution_input_injection,
    restore_reserved_execution_input_injection,
)
from kait_os_main.core.runtime.service_ports import (
    append_execution_journal_event_isolated,
    read_execution_journal_page,
    consume_execution_pending_input_injection_state,
    publish_execution_pending_input_runtime_snapshot,
)
from .state import RecursionState
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps, to_json_compatible
from kait_os_main.utils.logger import mask_identifier


logger = logging.getLogger(__name__)
observability_logger = logging.getLogger("kait_os_main.core.context.observability")

_INPUT_INJECTION_RECEIPT_SOURCE = "execution_runner_input_injection_consumed"
_INPUT_INJECTION_PROJECTION_DATA_FIELDS = frozenset(
    {
        "message_id",
        "projection_admission_receipt",
        "projection_coverage_receipt",
        "projection_coverage_receipts",
    }
)


class RecursionExecutionIdentity(TypedDict):
    execution_id: str | None
    session_id: str | None
    ai_instance_id: str | None
    user_id: str | None
    turn_id: str | None


class InputAdmissionCycle(Protocol):
    iteration: int
    ai_text: str
    ai_message: object | None


class ResetAssistantBoundary(Protocol):
    def __call__(self) -> None: ...


InputCycleT = TypeVar("InputCycleT", bound=InputAdmissionCycle)
InputCycleContraT = TypeVar("InputCycleContraT", bound=InputAdmissionCycle, contravariant=True)


class CloseInputToolPhase(Protocol[InputCycleContraT]):
    def __call__(self, cycle: InputCycleContraT, *, steering_preview: str) -> AsyncIterator[str]: ...


class InputProjection(TypedDict):
    message_id: object
    bubble_time: NotRequired[str | None]
    journal_seq: int | None
    journal_execution_id: str | None


class ActorAdmission(InputProjection):
    message: Message
    metadata: dict[str, Any]
    durable_receipt_reconciled: NotRequired[bool]


class InputTurnStart(TypedDict):
    user_message: Any
    text: str
    attachments: list[Any]
    metadata: dict[str, Any]
    message_id: str | None
    journal_seq: NotRequired[int]
    journal_execution_id: NotRequired[str]


class RecursionInputInjectionCoordinator:
    """Coordinates the zero-regression input-injection durability order.

    Required order:
    1. reserve the process-local FIFO head without acknowledging it
    2. close current tool phase, including interrupted synthetic tool results
    3. flush completed assistant/tool tail as ``assistant_stream_progress``
    4. append current partial assistant content as ``partial_content``
    5. append reserved user steering as journal-backed ``input_injection``
    6. compare-and-ack the durable FIFO head, then ack the local reservation
    7. publish the consumed snapshot and update in-memory recursion history
    8. emit live input injection / consumed events for streaming clients
    """

    def __init__(
        self,
        *,
        messages: list[Message],
        recursion_state: RecursionState,
        processor_config: MutableMapping[str, object],
        reset_assistant_boundary: ResetAssistantBoundary,
    ) -> None:
        self.messages = messages
        self.recursion_state = recursion_state
        self.processor_config = processor_config
        self.reset_assistant_boundary = reset_assistant_boundary
        self._admission_receipts: dict[str, dict[str, Any]] = {}
        self._pending_turn_start: InputTurnStart | None = None

    @property
    def has_pending_turn_start(self) -> bool:
        return self._pending_turn_start is not None

    def take_pending_turn_start(self) -> InputTurnStart | None:
        payload = self._pending_turn_start
        self._pending_turn_start = None
        return payload

    @staticmethod
    def _pending_identity(pending: dict[str, Any]) -> str:
        metadata = pending.get("metadata") if isinstance(pending.get("metadata"), dict) else {}
        injection_id = str(
            metadata.get("injection_id") or metadata.get("input_injection_id") or pending.get("injection_id") or ""
        ).strip()
        if injection_id:
            return injection_id
        return f"payload:{sha256(safe_json_dumps(pending, sort_keys=True).encode('utf-8')).hexdigest()}"

    def _get_admission_receipt(
        self,
        pending_identity: str,
        pending: dict[str, Any],
    ) -> dict[str, Any] | None:
        receipt = self._admission_receipts.get(pending_identity)
        if receipt is None:
            return None
        if receipt.get("pending") != pending:
            raise RuntimeError(
                f"pending input retry identity resolved to a different payload: identity={pending_identity}"
            )
        return receipt

    @staticmethod
    def _build_text_content_parts(text: Any) -> list[dict[str, Any]]:
        normalized_text = str(text or "").strip()
        if not normalized_text:
            return []
        return [{"type": "text", "text": normalized_text}]

    def _build_projection_identity_metadata(self, *, identity: RecursionExecutionIdentity) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        execution_id = str(identity["execution_id"] or "").strip()
        turn_id = identity["turn_id"]
        if execution_id:
            metadata["execution_id"] = execution_id
        if turn_id:
            metadata["turn_id"] = turn_id
        return metadata

    def _build_partial_projection_metadata(self, *, identity: RecursionExecutionIdentity) -> dict[str, Any]:
        metadata = self._build_projection_identity_metadata(identity=identity)
        metadata["interrupted"] = True
        metadata["interrupt_reason"] = "input_injection"
        metadata["synthetic_interrupted"] = True
        metadata["synthetic_interrupted_source"] = "partial_content"
        metadata["processor_termination"] = build_processor_termination_payload(
            ProcessorTerminationClass.USER_INTERRUPT,
            details=clone_json_value(
                {
                    "producer": "recursion_journal",
                    "event_type": "partial_content",
                    "reason": "input_injection",
                }
                or {}
            ),
        )
        return metadata

    async def _flush_completed_message_tail_before_input_injection(
        self, *, identity: RecursionExecutionIdentity, initial_msg_count: int
    ) -> bool:
        execution_id = str(identity["execution_id"] or "").strip()
        if not execution_id:
            return False

        tail_messages = list(self.messages[initial_msg_count:])
        if not tail_messages:
            return False

        from kait_os_main.core.execution.response_processor import ResponseProcessor

        projection = ResponseProcessor.build_canonical_turn_projection(new_messages_for_turn=tail_messages)
        canonical_turn_transcript = projection.transcript
        if not canonical_turn_transcript:
            return False

        completed_count = projection.source_count
        metadata_payload = clone_json_value(projection.assistant_metadata or {})
        metadata_payload.update(self._build_projection_identity_metadata(identity=identity))
        metadata_payload["processor_termination"] = build_processor_termination_payload(
            ProcessorTerminationClass.USER_INTERRUPT,
            details=clone_json_value(
                {
                    "producer": "recursion_journal",
                    "event_type": "assistant_stream_progress",
                    "reason": "input_injection",
                    "tail_message_count": completed_count,
                }
                or {}
            ),
        )
        transcript_fingerprint = sha256(
            safe_json_dumps(
                {
                    "initial_msg_count": initial_msg_count,
                    "canonical_turn_transcript": canonical_turn_transcript,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:16]

        await append_execution_journal_event_isolated(
            execution_id=execution_id,
            event_type="assistant_stream_progress",
            data={
                "message_id": None,
                "content": None,
                "metadata": metadata_payload,
                "canonical_turn_transcript": clone_json_value(canonical_turn_transcript),
                "processing_time_ms": None,
            },
            session_id=str(identity["session_id"] or "").strip() or None,
            ai_instance_id=str(identity["ai_instance_id"] or "").strip() or None,
            user_id=str(identity["user_id"] or "").strip() or None,
            turn_id=metadata_payload.get("turn_id"),
            source="recursion_input_injection_flush",
            transition_reason=RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
            idempotency_key=":".join(
                [
                    "recursion_input_injection_flush",
                    execution_id,
                    str(initial_msg_count),
                    transcript_fingerprint,
                ]
            ),
        )
        # The journal fact makes the tail recoverable, but it does not prove that the
        # next ContextBuilder read already owns the assistant/tool rows. Keep the
        # local occurrence above ``initial_msg_count`` until rebuilt history presents
        # its complete durable occurrence receipt; the refresh deduper retires it then.
        logger.info(
            "[Recursion] Flushed completed recursion tail before input injection: count=%s",
            completed_count,
        )
        return True

    @staticmethod
    def _pending_identity_digest(pending_identity: str | None) -> str | None:
        normalized = str(pending_identity or "").strip()
        return sha256(normalized.encode("utf-8")).hexdigest() if normalized else None

    @staticmethod
    def _message_has_pending_identity(message: Any, *, pending_identity: str, role: str) -> bool:
        if str(getattr(message, "role", "") or "").strip().lower() != role:
            return False
        metadata = getattr(message, "metadata", None)
        return bool(
            isinstance(metadata, dict) and str(metadata.get("pending_input_identity") or "").strip() == pending_identity
        )

    async def _append_partial_assistant_message_before_input_injection(
        self, cycle: InputAdmissionCycle, *, pending_identity: str | None = None, identity: RecursionExecutionIdentity
    ) -> bool:
        partial_content = self._build_text_content_parts(cycle.ai_text)
        if not partial_content:
            return False
        if self.messages and cycle.ai_message is not None and self.messages[-1] is cycle.ai_message:
            return False

        normalized_pending_identity = str(pending_identity or "").strip() or None
        if normalized_pending_identity and any(
            self._message_has_pending_identity(
                message,
                pending_identity=normalized_pending_identity,
                role="assistant",
            )
            for message in self.messages
        ):
            return False

        execution_id = str(identity["execution_id"] or "").strip()
        partial_metadata = self._build_partial_projection_metadata(identity=identity)
        if normalized_pending_identity:
            partial_metadata["pending_input_identity"] = normalized_pending_identity
        pending_digest = self._pending_identity_digest(normalized_pending_identity)
        if execution_id:
            await append_execution_journal_event_isolated(
                execution_id=execution_id,
                event_type="partial_content",
                data={
                    "content": clone_json_value(partial_content),
                    "metadata": clone_json_value(partial_metadata),
                    "canonical_turn_transcript": [
                        {
                            "role": "assistant",
                            "content": clone_json_value(partial_content),
                            "tool_calls": None,
                        }
                    ],
                },
                session_id=str(identity["session_id"] or "").strip() or None,
                ai_instance_id=str(identity["ai_instance_id"] or "").strip() or None,
                user_id=str(identity["user_id"] or "").strip() or None,
                turn_id=partial_metadata.get("turn_id"),
                source="recursion_abort_partial_content",
                idempotency_key=(f"recursion_abort_partial_content:{pending_digest}" if pending_digest else None),
                transition_reason=RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
            )

        self.messages.append(
            Message.assistant(
                clone_json_value(partial_content),
                metadata=clone_json_value(partial_metadata),
            )
        )
        update_message_count = getattr(self.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.messages))
        return True

    @staticmethod
    def _projected_bubble_time(payload: object, message_id: object) -> str | None:
        if not message_id or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("message_id") != str(message_id):
            return None
        receipt = data.get("projection_admission_receipt")
        if (
            not isinstance(receipt, dict) or receipt.get("status") != "committed"
            or receipt.get("message_id") != str(message_id)
        ):
            return None
        return normalize_message_time(receipt.get("timestamp"))

    def _bind_steering_time(self, message: Message, timestamp: str | None) -> None:
        # Preserve raw admission, SSE and durable content. Already converted
        # history owns its envelope; a live row must never wrap it again.
        meta = message.metadata or {}
        if (
            not timestamp or not self.messages
            or (getattr(self.messages[0], "metadata", None) or {}).get(TIMESTAMPED_MODEL_HISTORY) is not True
            or meta.get("durable_owner_input_boundary") is not True or meta.get("durable_actor_input_boundary")
            or meta.get("input_injection_owner") != "runtime_actor_input" or meta.get("history_message_id")
            or MESSAGE_TIMING in meta or not message.content
        ):
            return
        for key in ("actor", "ingress_actor"):
            actor = meta.get(key)
            if actor and (not isinstance(actor, dict) or (actor.get("kind") or actor.get("type")) != "owner_user"):
                return
        if user_bubble_timestamp({"role": "user", "metadata": meta, "timestamp": timestamp}):
            message.metadata = {**meta, STEERING_BUBBLE_TIME: timestamp}

    async def _admit_actor_input(
        self,
        *,
        injected_user_message: Any,
        injected_attachments: list[Any],
        injected_metadata: dict[str, Any],
        cycle: InputAdmissionCycle | None = None,
        pending_identity: str | None = None,
        identity: RecursionExecutionIdentity,
        initial_msg_count: int,
        announce_boundary: bool = True,
    ) -> ActorAdmission:
        if cycle is not None:
            await self._flush_completed_message_tail_before_input_injection(
                identity=identity, initial_msg_count=initial_msg_count
            )
            await self._append_partial_assistant_message_before_input_injection(
                cycle, pending_identity=pending_identity, identity=identity
            )

        input_projection = await self._append_consumed_input_injection_fact(
            injected_user_message=injected_user_message,
            injected_attachments=injected_attachments if isinstance(injected_attachments, list) else [],
            injected_metadata=injected_metadata if isinstance(injected_metadata, dict) else {},
            pending_identity=pending_identity,
            identity=identity,
        )
        projected_input_message_id = input_projection.get("message_id")
        input_journal_seq = input_projection.get("journal_seq")
        input_journal_execution_id = input_projection.get("journal_execution_id")
        normalized_input_metadata = self._normalize_consumed_input_injection_metadata(
            injected_metadata if isinstance(injected_metadata, dict) else {}
        )
        normalized_pending_identity = str(pending_identity or "").strip() or None
        if normalized_pending_identity:
            normalized_input_metadata["pending_input_identity"] = normalized_pending_identity
        if announce_boundary:
            self.reset_assistant_boundary()
            turn_start_payload: InputTurnStart = {
                "user_message": clone_json_value(injected_user_message),
                "text": extract_text(injected_user_message),
                "attachments": clone_json_value(injected_attachments if isinstance(injected_attachments, list) else []),
                "metadata": clone_json_value(normalized_input_metadata),
                "message_id": str(projected_input_message_id or "").strip() or None,
            }
            if input_journal_seq is not None and input_journal_execution_id:
                turn_start_payload["journal_seq"] = input_journal_seq
                turn_start_payload["journal_execution_id"] = input_journal_execution_id
            self._pending_turn_start = turn_start_payload

        injected_msg = None
        if normalized_pending_identity:
            for candidate in reversed(self.messages):
                if self._message_has_pending_identity(
                    candidate,
                    pending_identity=normalized_pending_identity,
                    role="user",
                ):
                    injected_msg = candidate
                    break
        if injected_msg is None:
            injected_msg = Message.user(injected_user_message)
            if normalized_input_metadata:
                injected_msg.metadata = clone_json_value(normalized_input_metadata)
            self.messages.append(injected_msg)
            update_message_count = getattr(self.recursion_state, "update_message_count", None)
            if callable(update_message_count):
                update_message_count(len(self.messages))
        self._bind_steering_time(injected_msg, input_projection.get("bubble_time"))
        return {
            "message": injected_msg,
            "message_id": projected_input_message_id,
            "journal_seq": input_journal_seq,
            "journal_execution_id": input_journal_execution_id,
            "metadata": normalized_input_metadata,
        }

    async def _append_consumed_input_injection_fact(
        self,
        *,
        injected_user_message: Any,
        injected_attachments: list[Any],
        injected_metadata: dict[str, Any],
        pending_identity: str | None = None,
        identity: RecursionExecutionIdentity,
    ) -> InputProjection:
        execution_id = str(identity["execution_id"] or "").strip()
        if not execution_id:
            return {
                "message_id": None,
                "journal_seq": None,
                "journal_execution_id": None,
            }

        projection_metadata = self._build_projection_identity_metadata(identity=identity)
        injection_id = str(
            injected_metadata.get("injection_id") or injected_metadata.get("input_injection_id") or ""
        ).strip()
        stable_identity = str(pending_identity or injection_id or "").strip()
        idempotency_digest = sha256(stable_identity.encode("utf-8")).hexdigest() if stable_identity else None
        skill_invocation = injected_metadata.get("skill_invocation") if isinstance(injected_metadata, dict) else None
        if isinstance(skill_invocation, dict) and skill_invocation.get("skill_name"):
            await append_execution_journal_event_isolated(
                execution_id=execution_id,
                event_type="skill_invoked",
                data={
                    "skill_invocation": clone_json_value(skill_invocation),
                    "metadata": clone_json_value(injected_metadata),
                    "canonical_turn_transcript_hint": "skill_input_injection",
                },
                session_id=str(identity["session_id"] or "").strip() or None,
                ai_instance_id=str(identity["ai_instance_id"] or "").strip() or None,
                user_id=str(identity["user_id"] or "").strip() or None,
                turn_id=projection_metadata.get("turn_id"),
                source="execution_runner_skill_invoked",
                idempotency_key=(f"skill_invoked:{idempotency_digest}" if idempotency_digest else None),
                transition_reason=RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
            )

        processor_termination = build_processor_termination_payload(
            ProcessorTerminationClass.STEERING_REENTRY,
            details=clone_json_value(
                {
                    "producer": "recursion_journal",
                    "event_type": EventType.INPUT_INJECTION.value,
                    "reason": "input_injection",
                    "has_attachments": bool(injected_attachments),
                    "text_length": len(extract_text(injected_user_message) or ""),
                }
                or {}
            ),
        )
        input_metadata = self._normalize_consumed_input_injection_metadata(injected_metadata)
        if isinstance(input_metadata, dict):
            input_metadata.setdefault("processor_termination", clone_json_value(processor_termination))
            if stable_identity:
                input_metadata["pending_input_identity"] = stable_identity
        idempotency_key = f"input_injection:{idempotency_digest}" if idempotency_digest else None

        row = await append_execution_journal_event_isolated(
            execution_id=execution_id,
            event_type=EventType.INPUT_INJECTION.value,
            data={
                "user_message": clone_json_value(injected_user_message),
                "text": extract_text(injected_user_message),
                "attachments": clone_json_value(injected_attachments),
                "metadata": input_metadata if isinstance(input_metadata, dict) else {},
                "processor_termination": processor_termination,
            },
            session_id=str(identity["session_id"] or "").strip() or None,
            ai_instance_id=str(identity["ai_instance_id"] or "").strip() or None,
            user_id=str(identity["user_id"] or "").strip() or None,
            turn_id=projection_metadata.get("turn_id"),
            source="execution_runner_input_injection_consumed",
            idempotency_key=idempotency_key,
            transition_reason=RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
        )
        projected_message_id = getattr(row, "projected_message_id", None)
        establishes_durable_chat_boundary = bool(
            projected_message_id
            and isinstance(input_metadata, dict)
            and (
                input_metadata.get("durable_owner_input_boundary") is True
                or input_metadata.get("durable_actor_input_boundary") is True
            )
        )
        if pending_identity and not establishes_durable_chat_boundary:
            raise RuntimeError(
                "pending input admission did not establish a durable projected boundary: "
                f"execution_id={execution_id} identity={pending_identity}"
            )
        raw_journal_seq = getattr(row, "seq", None)
        try:
            journal_seq = (
                int(raw_journal_seq) if establishes_durable_chat_boundary and raw_journal_seq is not None else None
            )
        except (TypeError, ValueError):
            journal_seq = None
        projection: InputProjection = {
            "message_id": projected_message_id,
            "journal_seq": journal_seq,
            "journal_execution_id": execution_id if journal_seq is not None else None,
        }
        bubble_time = self._projected_bubble_time(getattr(row, "payload", None), projected_message_id)
        if bubble_time:
            projection["bubble_time"] = bubble_time
        return projection

    @staticmethod
    def _canonical_input_injection_receipt_data(data: object) -> dict[str, Any]:
        canonical = clone_json_value(data) if isinstance(data, Mapping) else {}
        for field_name in _INPUT_INJECTION_PROJECTION_DATA_FIELDS:
            canonical.pop(field_name, None)
        return canonical

    def _build_expected_input_injection_receipt_data(
        self,
        *,
        execution_id: str,
        pending_identity: str,
        injected_user_message: Any,
        injected_attachments: list[Any],
        injected_metadata: dict[str, Any],
        identity: RecursionExecutionIdentity,
    ) -> dict[str, Any]:
        processor_termination = build_processor_termination_payload(
            ProcessorTerminationClass.STEERING_REENTRY,
            details=clone_json_value(
                {
                    "producer": "recursion_journal",
                    "event_type": EventType.INPUT_INJECTION.value,
                    "reason": "input_injection",
                    "has_attachments": bool(injected_attachments),
                    "text_length": len(extract_text(injected_user_message) or ""),
                }
                or {}
            ),
        )
        expected_metadata = self._normalize_consumed_input_injection_metadata(injected_metadata)
        expected_metadata.setdefault(
            "processor_termination",
            clone_json_value(processor_termination),
        )
        expected_metadata["pending_input_identity"] = pending_identity
        turn_id = self._build_projection_identity_metadata(identity=identity).get("turn_id")
        return sanitize_multimodal_payload(
            to_json_compatible(
                ensure_event_trace_payload(
                    {
                        "user_message": clone_json_value(injected_user_message),
                        "text": extract_text(injected_user_message),
                        "attachments": clone_json_value(injected_attachments),
                        "metadata": expected_metadata,
                        "processor_termination": processor_termination,
                    },
                    default_execution_id=execution_id,
                    default_turn_id=turn_id,
                )
            ),
            preserve_semantic_text=True,
        )

    async def _load_durable_input_injection_receipt(
        self,
        *,
        execution_id: str,
        pending_identity: str,
        pending: dict[str, Any],
        injected_user_message: Any,
        injected_attachments: list[Any],
        injected_metadata: dict[str, Any],
        identity: RecursionExecutionIdentity,
    ) -> ActorAdmission | None:
        digest = self._pending_identity_digest(pending_identity)
        if not digest:
            return None
        rows = await read_execution_journal_page(
            execution_id=execution_id,
            limit=1,
            idempotency_key=f"input_injection:{digest}",
        )
        if not rows:
            return None
        signal_data = rows[0].get("data") if isinstance(rows[0].get("data"), dict) else {}
        payload = signal_data.get("payload") if isinstance(signal_data.get("payload"), dict) else {}
        payload_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        metadata = payload_data.get("metadata") if isinstance(payload_data.get("metadata"), dict) else {}
        expected_event_type = EventType.INPUT_INJECTION.value
        expected_source = _INPUT_INJECTION_RECEIPT_SOURCE
        digest_key = f"input_injection:{digest}"
        identity_matches = (
            str(signal_data.get("execution_id") or "").strip() == execution_id
            and str(signal_data.get("event_type") or "").strip() == expected_event_type
            and str(signal_data.get("source") or "").strip() == expected_source
            and str(signal_data.get("idempotency_key") or "").strip() in {"", digest_key}
            and str(payload.get("execution_id") or "").strip() == execution_id
            and str(payload.get("event_type") or "").strip() == expected_event_type
            and str(payload.get("source") or "").strip() == expected_source
        )
        if not identity_matches or str(metadata.get("pending_input_identity") or "").strip() != pending_identity:
            raise RuntimeError(
                "durable pending-input receipt identity mismatch: "
                f"execution_id={execution_id} identity={pending_identity}"
            )
        expected_data = self._build_expected_input_injection_receipt_data(
            execution_id=execution_id,
            pending_identity=pending_identity,
            injected_user_message=injected_user_message,
            injected_attachments=injected_attachments,
            injected_metadata=injected_metadata,
            identity=identity,
        )
        if self._canonical_input_injection_receipt_data(payload_data) != self._canonical_input_injection_receipt_data(
            expected_data
        ):
            raise RuntimeError(
                "durable pending-input receipt payload mismatch: "
                f"execution_id={execution_id} identity={pending_identity}"
            )
        projected_message_id = str(
            signal_data.get("projected_message_id") or payload_data.get("message_id") or ""
        ).strip()
        if not projected_message_id or not (
            metadata.get("durable_owner_input_boundary") is True or metadata.get("durable_actor_input_boundary") is True
        ):
            return None
        raw_seq = signal_data.get("seq")
        try:
            journal_seq = int(raw_seq) if raw_seq is not None else None
        except (TypeError, ValueError):
            journal_seq = None
        await self._reconcile_durable_partial_input_boundary(
            execution_id=execution_id,
            pending_identity=pending_identity,
        )
        admission = self._reconcile_durable_input_injection_receipt(
            injected_user_message=injected_user_message,
            injected_attachments=injected_attachments,
            normalized_input_metadata=cast(dict[str, Any], metadata),
            projected_input_message_id=projected_message_id,
            input_journal_seq=journal_seq,
            input_journal_execution_id=execution_id if journal_seq is not None else None,
            pending_identity=pending_identity,
        )
        self._bind_steering_time(admission["message"], self._projected_bubble_time(payload, projected_message_id))
        admission["durable_receipt_reconciled"] = True
        return admission

    async def _reconcile_durable_partial_input_boundary(
        self,
        *,
        execution_id: str,
        pending_identity: str,
    ) -> None:
        digest = self._pending_identity_digest(pending_identity)
        if not digest:
            return
        rows = await read_execution_journal_page(
            execution_id=execution_id,
            limit=1,
            idempotency_key=f"recursion_abort_partial_content:{digest}",
        )
        if not rows:
            return
        signal_data = rows[0].get("data") if isinstance(rows[0].get("data"), dict) else {}
        if str(signal_data.get("event_type") or "").strip() != "partial_content":
            return
        payload = signal_data.get("payload") if isinstance(signal_data.get("payload"), dict) else {}
        payload_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        metadata = payload_data.get("metadata") if isinstance(payload_data.get("metadata"), dict) else {}
        if str(metadata.get("pending_input_identity") or "").strip() != pending_identity:
            raise RuntimeError(
                "durable pending-input partial receipt identity mismatch: "
                f"execution_id={execution_id} identity={pending_identity}"
            )
        if any(
            self._message_has_pending_identity(
                message,
                pending_identity=pending_identity,
                role="assistant",
            )
            for message in self.messages
        ):
            return
        partial_content = clone_json_value(payload_data.get("content"))
        if not partial_content:
            return
        self.messages.append(
            Message.assistant(
                partial_content,
                metadata=clone_json_value(metadata),
            )
        )
        update_message_count = getattr(self.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.messages))

    def _reconcile_durable_input_injection_receipt(
        self,
        *,
        injected_user_message: Any,
        injected_attachments: list[Any],
        normalized_input_metadata: dict[str, Any],
        projected_input_message_id: str,
        input_journal_seq: int | None,
        input_journal_execution_id: str | None,
        pending_identity: str,
    ) -> ActorAdmission:
        self.reset_assistant_boundary()
        turn_start_payload: InputTurnStart = {
            "user_message": clone_json_value(injected_user_message),
            "text": extract_text(injected_user_message),
            "attachments": clone_json_value(injected_attachments),
            "metadata": clone_json_value(normalized_input_metadata),
            "message_id": projected_input_message_id,
        }
        if input_journal_seq is not None and input_journal_execution_id:
            turn_start_payload["journal_seq"] = input_journal_seq
            turn_start_payload["journal_execution_id"] = input_journal_execution_id
        self._pending_turn_start = turn_start_payload

        injected_msg = None
        for candidate in reversed(self.messages):
            if self._message_has_pending_identity(
                candidate,
                pending_identity=pending_identity,
                role="user",
            ):
                injected_msg = candidate
                break
        if injected_msg is None:
            injected_msg = Message.user(injected_user_message)
            injected_msg.metadata = clone_json_value(normalized_input_metadata)
            self.messages.append(injected_msg)
            update_message_count = getattr(self.recursion_state, "update_message_count", None)
            if callable(update_message_count):
                update_message_count(len(self.messages))
        return {
            "message": injected_msg,
            "message_id": projected_input_message_id,
            "journal_seq": input_journal_seq,
            "journal_execution_id": input_journal_execution_id,
            "metadata": clone_json_value(normalized_input_metadata),
        }

    def _normalize_consumed_input_injection_metadata(self, injected_metadata: dict[str, Any]) -> dict[str, Any]:
        input_metadata = clone_json_value(injected_metadata)
        if not isinstance(input_metadata, dict):
            input_metadata = {}
        input_metadata.pop(STEERING_BUBBLE_TIME, None)
        input_metadata.setdefault("canonical_turn_transcript_hint", "steering_input")
        input_metadata.setdefault("input_injection_owner", "runtime_actor_input")
        # 사람(owner) steering은 "현재 활성 사용자 프롬프트"의 가장 정확한
        # 후보이므로 컴팩션 original prompt에서 제외하지 않는다. 합성 발신자
        # (resident_ai/worker_fact 등)의 user-role 주입만 제외한다 — 전부
        # 제외하면 steering 이후 컴팩션 요약이 과거 프롬프트를 보존하는
        # stale-objective 버그가 된다 (2026-07-11 보고).
        synthetic_ingress = False
        for actor_key in ("actor", "ingress_actor"):
            actor = input_metadata.get(actor_key)
            if not isinstance(actor, dict):
                continue
            actor_kind = str(actor.get("kind") or actor.get("type") or "").strip().lower()
            if actor_kind in {"resident_ai", "worker_fact"} or actor.get("synthetic") is True:
                synthetic_ingress = True
                if actor_key == "ingress_actor" and not isinstance(input_metadata.get("actor"), dict):
                    input_metadata["actor"] = clone_json_value(actor)
                break
        if synthetic_ingress:
            input_metadata.setdefault("exclude_from_compaction_original_user_prompt", True)
        if isinstance(input_metadata.get("skill_invocation"), dict):
            input_metadata["canonical_turn_transcript_hint"] = "skill_input_injection"
            input_metadata["input_injection_owner"] = "skill"
            input_metadata.setdefault("is_meta", True)
            input_metadata.setdefault("visibility", "model_context")
            input_metadata.setdefault("user_visible_projection", False)
            input_metadata.setdefault("exclude_from_compaction_original_user_prompt", True)
            self._merge_input_injection_runtime_mounts(input_metadata)
        elif synthetic_ingress:
            # Actor input remains a non-final/model-context continuation, but the
            # assistant response after it must not re-own the assistant/tool prefix
            # already flushed immediately before admission.
            input_metadata.setdefault("durable_actor_input_boundary", True)
        elif not synthetic_ingress:
            # 사람(owner) steering은 durable user row로 영속되는 진짜 인간
            # ingress이고, pre-steering assistant tail은 주입 시점 flush가 이미
            # durable하게 커밋했다. 터미널 canonical transcript는 이 경계에서
            # 잘려야 하며, 안 자르면 pre-steering 내용이 최종 턴에 다시
            # 영속되어 세션 히스토리에 이중 렌더된다 (2026-07-11 회귀).
            # 합성 발신자(resident_ai/worker_fact)·skill 주입은 계속 같은
            # actor-turn을 유지한다.
            input_metadata.setdefault("durable_owner_input_boundary", True)
        return input_metadata

    def _merge_input_injection_runtime_mounts(self, metadata: dict[str, Any]) -> None:
        if not isinstance(metadata, dict):
            return
        raw_mounts = metadata.get("runtime_mounts")
        if not isinstance(raw_mounts, list) or not raw_mounts:
            return
        merge_state = getattr(self.recursion_state, "merge_runtime_mounts", None)
        if callable(merge_state):
            merged = merge_state(raw_mounts)
        else:
            merged = [
                dict(item) for item in raw_mounts if isinstance(item, dict) and str(item.get("alias") or "").strip()
            ]
            recursion_state = self.recursion_state
            if recursion_state is not None:
                try:
                    setattr(recursion_state, "runtime_mounts", list(merged))
                except Exception:
                    logger.warning(
                        "[LoopIteration] Failed to set runtime_mounts on recursion state; "
                        "injected mounts will not be visible to subsequent tool calls",
                        exc_info=True,
                    )
        if not merged:
            return
        metadata["runtime_mounts"] = clone_json_value(merged)
        metadata["mount_aliases"] = [
            str(item.get("alias") or "").strip()
            for item in merged
            if isinstance(item, dict) and str(item.get("alias") or "").strip()
        ]
        processor_config = self.processor_config
        if isinstance(processor_config, dict):
            processor_config["runtime_mounts"] = clone_json_value(merged)
            processor_config["mounts"] = clone_json_value(merged)

    async def intercept_pending_input_injection(
        self,
        cycle: InputCycleT,
        *,
        identity: RecursionExecutionIdentity,
        initial_msg_count: int,
        streaming_enabled: bool,
        close_tool_phase: CloseInputToolPhase[InputCycleT],
    ) -> AsyncGenerator[str, None]:
        execution_id = identity["execution_id"]
        if not execution_id:
            return

        pending = reserve_next_execution_input_injection(str(execution_id))
        if not isinstance(pending, dict):
            return

        injected_user_message = pending.get("user_message", pending.get("text", ""))
        injected_attachments = pending.get("attachments", [])
        injected_metadata = pending.get("metadata", {})
        preview_text = extract_text(injected_user_message)
        masked_execution_id = mask_identifier(execution_id)
        injection_metadata = injected_metadata if isinstance(injected_metadata, dict) else {}
        ingress_actor = (
            injection_metadata.get("ingress_actor") if isinstance(injection_metadata.get("ingress_actor"), dict) else {}
        )
        injection_id = (
            str(injection_metadata.get("injection_id") or injection_metadata.get("input_injection_id") or "").strip()
            or None
        )
        logger.info(
            "[Recursion] Graceful input injection intercepted: execution=%s iteration=%s text_len=%s attachments=%s",
            masked_execution_id,
            cycle.iteration,
            len(preview_text or ""),
            len(injected_attachments) if isinstance(injected_attachments, list) else 0,
        )
        observability_logger.info(
            "[RuntimeInjection] execution=%s recursion=%s iteration=%s injection_id=%s source_actor=%s ingress_kind=%s attachments=%s text_len=%s",
            masked_execution_id,
            getattr(self.recursion_state, "recursion_id", None),
            cycle.iteration,
            injection_id,
            ingress_actor.get("name") or ingress_actor.get("id") or injection_metadata.get("source_actor"),
            ingress_actor.get("kind") or injection_metadata.get("ingress_kind"),
            len(injected_attachments) if isinstance(injected_attachments, list) else 0,
            len(preview_text or ""),
        )

        pending_identity = self._pending_identity(pending)
        receipt = self._get_admission_receipt(pending_identity, pending)
        if receipt is None:
            try:
                durable_admission = await self._load_durable_input_injection_receipt(
                    execution_id=str(execution_id),
                    pending_identity=pending_identity,
                    pending=pending,
                    injected_user_message=injected_user_message,
                    injected_attachments=(injected_attachments if isinstance(injected_attachments, list) else []),
                    injected_metadata=(injected_metadata if isinstance(injected_metadata, dict) else {}),
                    identity=identity,
                )
            except BaseException:
                restore_reserved_execution_input_injection(str(execution_id), pending)
                raise
            if durable_admission is not None:
                admission = durable_admission
            else:
                try:
                    async for event in close_tool_phase(
                        cycle,
                        steering_preview=preview_text,
                    ):
                        yield event

                    admission = await self._admit_actor_input(
                        injected_user_message=injected_user_message,
                        injected_attachments=(injected_attachments if isinstance(injected_attachments, list) else []),
                        injected_metadata=(injected_metadata if isinstance(injected_metadata, dict) else {}),
                        cycle=cycle,
                        pending_identity=pending_identity,
                        identity=identity,
                        initial_msg_count=initial_msg_count,
                    )
                except PendingInputSettledByTerminal:
                    try:
                        await consume_execution_pending_input_injection_state(
                            str(execution_id), expected_payload=pending,
                        )
                    except BaseException:
                        restore_reserved_execution_input_injection(str(execution_id), pending)
                        raise
                    if not acknowledge_reserved_execution_input_injection(str(execution_id), pending):
                        raise RuntimeError("terminally settled input lost its local reservation")
                    return  # No user boundary or model re-entry for a settled input.
                except BaseException:
                    restore_reserved_execution_input_injection(str(execution_id), pending)
                    raise
            receipt = {
                "pending": deepcopy(pending),
                "admission": deepcopy(admission),
                "durable_acked": False,
            }
            self._admission_receipts[pending_identity] = receipt
        else:
            cached_admission = deepcopy(receipt.get("admission"))
            if not isinstance(cached_admission, dict):
                raise RuntimeError(f"pending input admission receipt is invalid: identity={pending_identity}")
            admission = cast(ActorAdmission, cached_admission)

        if receipt.get("durable_acked") is not True:
            await consume_execution_pending_input_injection_state(
                str(execution_id),
                expected_payload=pending,
            )
            receipt["durable_acked"] = True
        if not acknowledge_reserved_execution_input_injection(str(execution_id), pending):
            raise RuntimeError(
                f"pending input local acknowledgement failed after admission: execution_id={execution_id}"
            )
        self._admission_receipts.pop(pending_identity, None)
        await publish_execution_pending_input_runtime_snapshot(
            str(execution_id),
            source="execution_runner_input_injection_consumed",
        )

        projected_input_message_id = admission.get("message_id")
        input_journal_seq = admission.get("journal_seq")
        input_journal_execution_id = admission.get("journal_execution_id")
        normalized_input_metadata = admission.get("metadata") if isinstance(admission.get("metadata"), dict) else {}

        self.recursion_state.set_waiting_input_injection(False)
        logger.info("[Recursion] Input injection consumed. Re-igniting intelligence flow.")
        observability_logger.info(
            "[RuntimeInjectionResume] execution=%s recursion=%s iteration=%s projected_message_id=%s resume_strategy=next_iteration",
            masked_execution_id,
            getattr(self.recursion_state, "recursion_id", None),
            cycle.iteration,
            str(projected_input_message_id or "").strip() or None,
        )

        if not streaming_enabled:
            return

        yield safe_json_dumps(
            {
                "event": EventType.INPUT_INJECTION.value,
                "data": {
                    "user_message": injected_user_message,
                    "text": preview_text,
                    "attachments": injected_attachments if isinstance(injected_attachments, list) else [],
                    "inject_as": "user",
                    "end_current_turn": False,
                    "source_tool": "user_input_injection",
                    "metadata": injected_metadata if isinstance(injected_metadata, dict) else {},
                    "recursion_id": self.recursion_state.recursion_id,
                },
            }
        )
        consumed_data = {
            "user_message": injected_user_message,
            "text": preview_text,
            "attachments": injected_attachments if isinstance(injected_attachments, list) else [],
            "metadata": injected_metadata if isinstance(injected_metadata, dict) else {},
            "message_id": str(projected_input_message_id or "").strip() or None,
            "recursion_id": self.recursion_state.recursion_id,
        }
        if input_journal_seq is not None and input_journal_execution_id:
            consumed_data["journal_seq"] = input_journal_seq
            consumed_data["journal_execution_id"] = input_journal_execution_id
        yield safe_json_dumps(
            {
                "event": EventType.INPUT_CONSUMED.value,
                "data": consumed_data,
            }
        )
