from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Any, Literal
from uuid import UUID, uuid4

from kait_os_main.core.common.events import EventType, normalize_event_envelope
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.execution.process_identity import build_execution_process_identity
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

_DIRECT_PERSONAL_EPHEMERAL_HANDOFF_KEY = "direct_personal_ephemeral_handoff"
_DIRECT_PERSONAL_EPHEMERAL_HANDOFF_SCHEMA = "kait.direct_personal_ephemeral_handoff.v1"
DIRECT_PERSONAL_PROCESS_IDENTITY = build_execution_process_identity(
    component="api-direct-personal-conversation"
)

DIRECT_PIPELINE_TERMINALS = frozenset(
    {
        EventType.PIPELINE_END.value,
        EventType.PIPELINE_COMPLETE.value,
        EventType.PIPELINE_INTERRUPTED.value,
        "pipeline_complete",
    }
)
DIRECT_EXECUTION_TERMINALS = frozenset(
    {
        EventType.EXECUTION_COMPLETE.value,
        EventType.EXECUTION_ERROR.value,
        EventType.EXECUTION_TIMEOUT.value,
        "complete",
        "timeout",
    }
)
DIRECT_PRETERMINAL_ERRORS = frozenset(
    {
        EventType.ERROR.value,
        "error",
    }
)


def resolve_direct_personal_pipeline_terminal_kind(
    event_type: Any,
    event_data: Any,
) -> str | None:
    """Canonical terminal name for one direct-personal stream envelope.

    The conversation terminal flow ships ``pipeline_end`` as an idle
    ``pipeline_status_update``. That renamed shape is the durable terminal, but
    the orchestrator also emits a bare idle status broadcast after it, which is
    not a terminal at all.
    """
    from kait_os_main.services.events.event_types import (
        is_canonical_idle_terminal_event,
        is_pipeline_idle_status_heartbeat,
    )

    normalized_type = str(event_type or "").strip()
    if normalized_type in DIRECT_PIPELINE_TERMINALS:
        return normalized_type
    if not is_canonical_idle_terminal_event(normalized_type, event_data):
        return None
    if is_pipeline_idle_status_heartbeat(normalized_type, event_data):
        return None
    return EventType.PIPELINE_END.value


class DirectPersonalIngressAuthorityError(RuntimeError):
    """A personal Graph turn tried to enter without the exact durable runner actor."""


@dataclass(frozen=True, slots=True)
class DirectPersonalIngressDecision:
    kind: Literal["world_bypass", "runner_reentry", "outer_admission"]
    request: ConversationTurnRequest
    execution_id: str | None


@dataclass(frozen=True, slots=True)
class _DirectPersonalEphemeralPayload:
    token: UUID
    execution_id: UUID
    user_id: UUID
    session_id: UUID
    ai_instance_id: UUID
    client_secrets: dict[str, Any] | None
    custom_tools: list[dict[str, Any]] | None


_ephemeral_lock = Lock()
_ephemeral_payloads: dict[UUID, _DirectPersonalEphemeralPayload] = {}


def _coerce_uuid(value: Any, *, field: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise DirectPersonalIngressAuthorityError(f"{field} must be a UUID") from None


def _clone_optional_dict(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not value:
        return None
    cloned = clone_json_value(value)
    return cloned if isinstance(cloned, dict) else None


def _clone_optional_tool_list(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, list) or not value:
        return None
    cloned = clone_json_value(value)
    if not isinstance(cloned, list) or not all(isinstance(item, dict) for item in cloned):
        raise ValueError("custom_tools must be a list of objects")
    return cloned


def register_direct_personal_ephemeral_payload(
    *,
    execution_id: UUID,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
    client_secrets: dict[str, Any] | None,
    custom_tools: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Register non-persistable request data and return only its durable binding marker."""

    secrets = _clone_optional_dict(client_secrets)
    tools = _clone_optional_tool_list(custom_tools)
    if secrets is None and tools is None:
        return None

    token = uuid4()
    payload = _DirectPersonalEphemeralPayload(
        token=token,
        execution_id=execution_id,
        user_id=user_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        client_secrets=secrets,
        custom_tools=tools,
    )
    with _ephemeral_lock:
        if execution_id in _ephemeral_payloads:
            raise RuntimeError("direct personal ephemeral payload is already registered")
        _ephemeral_payloads[execution_id] = payload

    fields: list[str] = []
    if secrets is not None:
        fields.append("client_secrets")
    if tools is not None:
        fields.append("custom_tools")
    return {
        "schema": _DIRECT_PERSONAL_EPHEMERAL_HANDOFF_SCHEMA,
        "token": str(token),
        "fields": fields,
    }


def consume_direct_personal_ephemeral_payload(
    *,
    execution_snapshot: dict[str, Any],
    input_data: dict[str, Any],
) -> dict[str, Any]:
    """Claim the exact same-process payload required by a durable direct execution."""

    marker = input_data.get(_DIRECT_PERSONAL_EPHEMERAL_HANDOFF_KEY)
    if marker is None:
        return {}
    if not isinstance(marker, dict):
        raise ValueError("direct personal ephemeral handoff marker must be an object")
    if marker.get("schema") != _DIRECT_PERSONAL_EPHEMERAL_HANDOFF_SCHEMA:
        raise ValueError("unsupported direct personal ephemeral handoff schema")

    execution_id = _coerce_uuid(execution_snapshot.get("execution_id"), field="execution_id")
    token = _coerce_uuid(marker.get("token"), field="ephemeral handoff token")
    expected_scope = (
        execution_id,
        _coerce_uuid(execution_snapshot.get("user_id"), field="user_id"),
        _coerce_uuid(execution_snapshot.get("session_id"), field="session_id"),
        _coerce_uuid(execution_snapshot.get("ai_instance_id"), field="ai_instance_id"),
    )

    with _ephemeral_lock:
        payload = _ephemeral_payloads.pop(execution_id, None)
    if payload is None:
        raise RuntimeError(
            "required direct personal ephemeral payload is unavailable; "
            "the execution cannot be replayed without changing request semantics"
        )
    observed_scope = (
        payload.execution_id,
        payload.user_id,
        payload.session_id,
        payload.ai_instance_id,
    )
    if payload.token != token or observed_scope != expected_scope:
        raise DirectPersonalIngressAuthorityError(
            "direct personal ephemeral payload binding does not match the execution owner"
        )

    declared_fields = marker.get("fields")
    expected_fields: list[str] = []
    if payload.client_secrets is not None:
        expected_fields.append("client_secrets")
    if payload.custom_tools is not None:
        expected_fields.append("custom_tools")
    if declared_fields != expected_fields:
        raise DirectPersonalIngressAuthorityError(
            "direct personal ephemeral payload field receipt is inconsistent"
        )
    return {
        "client_secrets": _clone_optional_dict(payload.client_secrets),
        "custom_tools": _clone_optional_tool_list(payload.custom_tools),
    }


def clear_direct_personal_ephemeral_payload(execution_id: Any) -> None:
    try:
        execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    except (TypeError, ValueError, AttributeError):
        return
    with _ephemeral_lock:
        _ephemeral_payloads.pop(execution_uuid, None)


def _request_attachments_for_storage(request: ConversationTurnRequest) -> list[dict[str, Any]] | None:
    stored: list[dict[str, Any]] = []
    for attachment in request.attachments or []:
        if hasattr(attachment, "model_dump"):
            item = attachment.model_dump(exclude_none=True)
        elif isinstance(attachment, dict):
            item = clone_json_value(attachment)
        else:
            raise ValueError("conversation attachment must be an object")
        if not isinstance(item, dict):
            raise ValueError("conversation attachment could not be normalized")
        stored.append(item)
    return stored or None


def is_authenticated_direct_personal_owner_input(
    request: ConversationTurnRequest,
) -> bool:
    """Distinguish public human-owner ingress from internal/external actors.

    Public HTTP/WS/OpenAI/voice adapters sanitize authority metadata before this
    boundary, so an absent actor/source is the normal authenticated Owner shape.
    Internal and messenger producers carry their server-owned actor/source and
    must never receive an Owner-input attestation merely because they execute in
    the account owner's personal session.
    """

    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    source = str(metadata.get("source") or "").strip().lower()
    actor = metadata.get("actor")
    if isinstance(actor, dict):
        actor_kind = str(actor.get("kind") or "").strip().lower()
        actor_origin = str(actor.get("origin") or "").strip().lower()
        if actor_kind != "owner_user" or actor_origin not in {"", "human_input"}:
            return False
    elif actor is not None:
        return False

    if source and source not in {"human_input", "chat"}:
        return False
    return True


def _build_direct_personal_ingress_marker() -> dict[str, Any]:
    from kait_os_main.services.execution.direct_personal_pending_recovery import (
        build_direct_personal_ingress_marker,
    )

    return build_direct_personal_ingress_marker(
        process_identity=DIRECT_PERSONAL_PROCESS_IDENTITY,
    )


def serialize_direct_personal_input_data(
    *,
    request: ConversationTurnRequest,
    interrupt_mode: str,
    turn_id: str,
    ephemeral_marker: dict[str, Any] | None,
) -> dict[str, Any]:
    metadata = clone_json_value(request.metadata) if isinstance(request.metadata, dict) else {}
    if not isinstance(metadata, dict):
        metadata = {}
    metadata["turn_id"] = turn_id
    source = str(metadata.get("source") or "human_input").strip() or "human_input"
    input_data: dict[str, Any] = {
        "source": source,
        "ai_instance_id": str(request.ai_instance_id),
        "session_id": str(request.session_id) if request.session_id else None,
        "session_seed": str(request.session_seed) if request.session_seed else None,
        "user_message": clone_json_value(request.user_message),
        "attachments": _request_attachments_for_storage(request),
        "input_type": request.input_type,
        "world_session_id": None,
        "metadata": metadata,
        "filter_params": (
            clone_json_value(request.filter_params)
            if isinstance(request.filter_params, dict)
            else request.filter_params
        ),
        "start_node_id": request.start_node_id,
        "interrupt_mode": interrupt_mode,
        "direct_personal_ingress": _build_direct_personal_ingress_marker(),
    }
    if ephemeral_marker is not None:
        input_data[_DIRECT_PERSONAL_EPHEMERAL_HANDOFF_KEY] = ephemeral_marker
    return input_data


def stream_event_from_envelope(envelope: Any) -> str | None:
    if not isinstance(envelope, dict):
        return None
    normalized = normalize_event_envelope(envelope)
    if not isinstance(normalized, dict) or not normalized.get("event"):
        return None
    return safe_json_dumps(normalized, ensure_ascii=False)

__all__ = [
    "DIRECT_EXECUTION_TERMINALS",
    "DIRECT_PERSONAL_PROCESS_IDENTITY",
    "DIRECT_PIPELINE_TERMINALS",
    "DIRECT_PRETERMINAL_ERRORS",
    "DirectPersonalIngressAuthorityError",
    "DirectPersonalIngressDecision",
    "clear_direct_personal_ephemeral_payload",
    "consume_direct_personal_ephemeral_payload",
    "is_authenticated_direct_personal_owner_input",
    "register_direct_personal_ephemeral_payload",
    "resolve_direct_personal_pipeline_terminal_kind",
    "serialize_direct_personal_input_data",
    "stream_event_from_envelope",
]

