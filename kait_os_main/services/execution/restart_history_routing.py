from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.utils.text_coercion import coerce_optional_text

_RESTART_CONTINUATION_SOURCE = "restart_continuation"
_RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION = "runtime_resume_capsule.v1"


def _normalize_uuid_text(value: Any) -> str | None:
    normalized = coerce_optional_text(value)
    if normalized is None:
        return None
    try:
        return str(UUID(normalized))
    except (TypeError, ValueError, AttributeError):
        return None


def _normalized_input_data(state: Any) -> dict[str, Any]:
    raw = getattr(state, "input_data", None)
    return raw if isinstance(raw, dict) else {}


def _matches_identity(*, state: Any, session_id: Any, user_id: Any, ai_instance_id: Any) -> bool:
    expected_session_id = _normalize_uuid_text(session_id)
    expected_user_id = _normalize_uuid_text(user_id)
    expected_ai_instance_id = _normalize_uuid_text(ai_instance_id)
    return bool(
        expected_session_id
        and expected_user_id
        and expected_ai_instance_id
        and _normalize_uuid_text(getattr(state, "session_id", None)) == expected_session_id
        and _normalize_uuid_text(getattr(state, "user_id", None)) == expected_user_id
        and _normalize_uuid_text(getattr(state, "ai_instance_id", None)) == expected_ai_instance_id
    )


def _matches_restart_input_contract(
    *,
    state: Any,
    current_execution_id: str,
    source_execution_id: str,
    session_id: Any,
    ai_instance_id: Any,
) -> bool:
    input_data = _normalized_input_data(state)
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return False
    capsule = metadata.get("runtime_resume_capsule")
    scope = capsule.get("scope") if isinstance(capsule, dict) else None
    if not isinstance(scope, dict):
        return False

    return bool(
        coerce_optional_text(input_data.get("source")) == _RESTART_CONTINUATION_SOURCE
        and coerce_optional_text(metadata.get("source")) == _RESTART_CONTINUATION_SOURCE
        and metadata.get("restart_continuation") is True
        and _normalize_uuid_text(metadata.get("continuation_execution_id")) == current_execution_id
        and _normalize_uuid_text(metadata.get("source_execution_id")) == source_execution_id
        and coerce_optional_text(capsule.get("schema_version")) == _RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION
        and _normalize_uuid_text(scope.get("source_execution_id")) == source_execution_id
        and _normalize_uuid_text(scope.get("session_id")) == _normalize_uuid_text(session_id)
        and _normalize_uuid_text(scope.get("ai_instance_id")) == _normalize_uuid_text(ai_instance_id)
    )


async def resolve_restart_history_source_execution_id(
    db: Any,
    *,
    current_execution_id: Any,
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
) -> str | None:
    """Resolve one trusted predecessor for restart-only model-history recovery.

    Client-supplied request metadata is never sufficient on its own. The current
    execution row and its persisted predecessor FK are the authority; the
    restart input metadata and capsule scope are only cross-checks.
    """

    normalized_current_execution_id = _normalize_uuid_text(current_execution_id)
    if normalized_current_execution_id is None:
        return None

    state = await crud_execution_state.get_execution_state(
        db,
        UUID(normalized_current_execution_id),
    )
    if state is None or not _matches_identity(
        state=state,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    ):
        return None

    source_execution_id = _normalize_uuid_text(
        getattr(state, "recovery_source_execution_id", None)
    )
    if source_execution_id is None:
        return None

    if not _matches_restart_input_contract(
        state=state,
        current_execution_id=normalized_current_execution_id,
        source_execution_id=source_execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    ):
        return None

    return source_execution_id


__all__ = ["resolve_restart_history_source_execution_id"]
