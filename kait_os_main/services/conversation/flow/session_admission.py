"""Identity-bound admission receipt for one conversation stream invocation.

ConversationService can recursively invoke ``stream_turn`` on the same object,
and shutdown fallback flushing can run from a different task.  A mutable bool
on the service therefore cannot prove which request was admitted.  This module
keeps a per-invocation state in a ContextVar and lets the active-stream handle
retain the same state object for cross-task shutdown binding.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator, Literal
from uuid import UUID

from kait_os_main.schemas.conversation import ConversationTurnRequest

StorageKind = Literal["personal", "world"]


def _normalize_uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


@dataclass(frozen=True, slots=True)
class TurnStorageAdmission:
    storage_kind: StorageKind
    storage_id: UUID
    user_id: UUID
    ai_instance_id: UUID


@dataclass(slots=True)
class TurnRuntimeState:
    source_request_identity: int
    source_session_id: UUID | None
    source_world_session_id: UUID | None
    user_id: UUID | None
    ai_instance_id: UUID | None
    execution_id: str | None
    turn_id: str | None
    admission: TurnStorageAdmission | None = None
    request_info: Any | None = None
    cancel_flush_attempted: bool = False
    preservation_receipt: dict[str, Any] | None = None

    canonical_request: ConversationTurnRequest | None = None
    long_input_admission_failed: bool = False
    long_input_admission_failure_reason: str | None = None

    goal_publication_held_at_start: bool = False
    goal_publication_reason: str | None = None
    goal_publication_goal_id: str | None = None
    goal_publication_receipt: dict[str, Any] | None = None

    terminal_transition_receipt: dict[str, Any] | None = None


_CURRENT_TURN_RUNTIME: ContextVar[TurnRuntimeState | None] = ContextVar(
    "conversation_turn_runtime",
    default=None,
)


def begin_turn_runtime(
    *,
    request: ConversationTurnRequest,
    user_id: Any,
    execution_id: str | None,
    turn_id: str | None,
) -> tuple[TurnRuntimeState, Any]:
    state = TurnRuntimeState(
        source_request_identity=id(request),
        source_session_id=_normalize_uuid(request.session_id),
        source_world_session_id=_normalize_uuid(request.world_session_id),
        user_id=_normalize_uuid(user_id),
        ai_instance_id=_normalize_uuid(request.ai_instance_id),
        execution_id=execution_id,
        turn_id=turn_id,
    )
    return state, _CURRENT_TURN_RUNTIME.set(state)


def reset_turn_runtime(token: Any) -> None:
    try:
        _CURRENT_TURN_RUNTIME.reset(token)
    except ValueError:
        # Async-generator finalization or worker continuations may close the
        # stream in a copied task context. A ContextVar token is bound to the
        # context that created it, so token reset is invalid there; clear the
        # current copied context instead of converting successful work into an
        # execution failure.
        _CURRENT_TURN_RUNTIME.set(None)


@contextmanager
def bind_turn_runtime(state: TurnRuntimeState | None) -> Iterator[None]:
    if state is None:
        yield
        return
    token = _CURRENT_TURN_RUNTIME.set(state)
    try:
        yield
    finally:
        reset_turn_runtime(token)


def get_current_turn_runtime() -> TurnRuntimeState | None:
    return _CURRENT_TURN_RUNTIME.get()


def record_turn_storage_admission(
    *,
    storage_kind: StorageKind,
    storage_id: Any,
    user_id: Any,
    ai_instance_id: Any,
) -> TurnStorageAdmission:
    state = get_current_turn_runtime()
    if state is None:
        raise RuntimeError("Conversation turn admission requires an active turn runtime")

    storage_uuid = _normalize_uuid(storage_id)
    user_uuid = _normalize_uuid(user_id)
    ai_uuid = _normalize_uuid(ai_instance_id)
    if storage_uuid is None or user_uuid is None or ai_uuid is None:
        raise ValueError("Conversation turn admission identities must be valid UUIDs")
    if state.user_id != user_uuid or state.ai_instance_id != ai_uuid:
        raise ValueError("Conversation turn admission identity does not match the stream invocation")

    expected_kind: StorageKind = "world" if state.source_world_session_id is not None else "personal"
    if storage_kind != expected_kind:
        raise ValueError("Conversation turn admission storage kind does not match the stream invocation")
    explicit_storage_id = state.source_world_session_id if storage_kind == "world" else state.source_session_id
    if explicit_storage_id is not None and explicit_storage_id != storage_uuid:
        raise ValueError("Conversation turn admission storage id does not match the stream invocation")

    receipt = TurnStorageAdmission(
        storage_kind=storage_kind,
        storage_id=storage_uuid,
        user_id=user_uuid,
        ai_instance_id=ai_uuid,
    )
    state.admission = receipt
    return receipt


def get_matching_turn_storage_admission(
    *,
    request: ConversationTurnRequest,
    user_id: Any,
) -> TurnStorageAdmission | None:
    state = get_current_turn_runtime()
    if state is None or state.source_request_identity != id(request):
        return None
    receipt = state.admission
    user_uuid = _normalize_uuid(user_id)
    ai_uuid = _normalize_uuid(request.ai_instance_id)
    if receipt is None or user_uuid is None or ai_uuid is None:
        return None
    if receipt.user_id != user_uuid or receipt.ai_instance_id != ai_uuid:
        return None

    if request.world_session_id is not None:
        world_uuid = _normalize_uuid(request.world_session_id)
        if receipt.storage_kind != "world" or world_uuid != receipt.storage_id:
            return None
    else:
        session_uuid = _normalize_uuid(request.session_id)
        if receipt.storage_kind != "personal":
            return None
        if session_uuid is not None and session_uuid != receipt.storage_id:
            return None
    return receipt


def record_canonical_turn_request(request: ConversationTurnRequest) -> None:
    """Bind the post-admission request without weakening source identity checks."""

    state = get_current_turn_runtime()
    if state is None:
        raise RuntimeError("Canonical request tracking requires an active turn runtime")
    state.canonical_request = request


def resolve_canonical_turn_request(
    source_request: ConversationTurnRequest,
) -> ConversationTurnRequest:
    """Resolve recovery input only for the exact admitted outer request object."""

    state = get_current_turn_runtime()
    if state is None or state.source_request_identity != id(source_request):
        return source_request
    return state.canonical_request or source_request


def mark_long_input_admission_failed(reason: object) -> None:
    state = get_current_turn_runtime()
    if state is None:
        return
    state.long_input_admission_failed = True
    normalized = str(reason or "").strip()
    state.long_input_admission_failure_reason = normalized or "long_input_admission_failed"


def record_current_request_info(request_info: Any) -> None:
    state = get_current_turn_runtime()
    if state is None:
        raise RuntimeError("Request tracking requires an active conversation turn runtime")
    state.request_info = request_info


__all__ = [
    "TurnRuntimeState",
    "TurnStorageAdmission",
    "begin_turn_runtime",
    "bind_turn_runtime",
    "get_current_turn_runtime",
    "get_matching_turn_storage_admission",
    "record_current_request_info",

    "record_canonical_turn_request",
    "resolve_canonical_turn_request",
    "mark_long_input_admission_failed",
    "record_turn_storage_admission",
    "reset_turn_runtime",
]
