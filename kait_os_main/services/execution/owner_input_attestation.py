"""Private durable provenance contract for exact authenticated Owner input.

Only authenticated execution ingress may create a provisional admission. Turn-start
persistence finalizes that admission against the exact canonical ChatMessage row.
The compact finalized boundary may travel through graph/tool context, but consumers
must re-verify the authoritative ExecutionState and ChatMessage rows.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.content import ensure_ucf, to_content_parts
from kait_os_main.utils.json_utils import clone_json_value

OWNER_INPUT_ATTESTATION_PIPELINE_KEY = "owner_input_attestation"
OWNER_INPUT_ATTESTATION_METADATA_KEY = "owner_input_attestation"
OWNER_INPUT_ATTESTATION_CONTRACT = "kait.owner_input_attestation"
OWNER_INPUT_ATTESTATION_VERSION = 1
OWNER_INPUT_ATTESTATION_STATE_PROVISIONAL = "provisional"
OWNER_INPUT_ATTESTATION_STATE_FINALIZED = "finalized"
JWT_ASYNC_EXECUTION_INGRESS_CLASS = "execution_execute"
JWT_DIRECT_PERSONAL_INGRESS_CLASS = "direct_personal_conversation"
JWT_AUTH_TYPE = "jwt"
EXPECTED_ACTOR_KIND = "owner_user"
EXPECTED_ACTOR_ORIGIN = "human_input"
EXPECTED_SOURCE = "human_input"


def _uuid_text(value: Any, *, field: str) -> str:
    try:
        return str(value if isinstance(value, UUID) else UUID(str(value)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Owner-input attestation {field} must be a UUID") from exc


def _strip_nul_chars(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_strip_nul_chars(item) for item in value]
    if isinstance(value, tuple):
        return [_strip_nul_chars(item) for item in value]
    if isinstance(value, dict):
        return {str(key).replace("\x00", ""): _strip_nul_chars(item) for key, item in value.items()}
    return value


def canonical_persisted_content_parts(value: Any) -> list[dict[str, Any]]:
    """Mirror MessageRepository's user-content persistence shape."""

    parts = to_content_parts(ensure_ucf(value))
    cleaned = [
        clone_json_value(part)
        for part in parts
        if not (isinstance(part, dict) and part.get("type") == "text" and not part.get("text"))
    ]
    normalized = _strip_nul_chars(cleaned)
    return normalized if isinstance(normalized, list) else []


def canonical_persisted_content_digest(value: Any) -> str:
    encoded = json.dumps(
        canonical_persisted_content_parts(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class AuthenticatedOwnerInputAdmission:
    """Non-JSON runtime capability issued only by an authenticated ingress owner."""

    attestation_id: UUID
    execution_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    session_id: UUID | None
    ingress_class: str
    auth_type: str


def serialize_authenticated_owner_input_admission(
    value: AuthenticatedOwnerInputAdmission,
) -> dict[str, Any]:
    if not isinstance(value, AuthenticatedOwnerInputAdmission):
        raise TypeError("authenticated_owner_input_admission must use the private typed contract")
    return {
        "contract": OWNER_INPUT_ATTESTATION_CONTRACT,
        "version": OWNER_INPUT_ATTESTATION_VERSION,
        "state": OWNER_INPUT_ATTESTATION_STATE_PROVISIONAL,
        "attestation_id": str(value.attestation_id),
        "execution_id": str(value.execution_id),
        "session_id": str(value.session_id) if value.session_id is not None else None,
        "user_id": str(value.user_id),
        "ai_instance_id": str(value.ai_instance_id),
        "ingress_class": value.ingress_class,
        "auth_type": value.auth_type,
        "expected_actor_kind": EXPECTED_ACTOR_KIND,
        "expected_actor_origin": EXPECTED_ACTOR_ORIGIN,
        "expected_source": EXPECTED_SOURCE,
    }


def build_jwt_execution_owner_input_admission(
    *,
    execution_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID | None,
) -> AuthenticatedOwnerInputAdmission:
    """Issue the only first-slice positive admission: JWT ``/execution/execute``."""

    return AuthenticatedOwnerInputAdmission(
        attestation_id=uuid4(),
        execution_id=execution_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        session_id=session_id,
        ingress_class=JWT_ASYNC_EXECUTION_INGRESS_CLASS,
        auth_type=JWT_AUTH_TYPE,
    )


def build_jwt_direct_personal_owner_input_admission(
    *,
    execution_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID,
) -> AuthenticatedOwnerInputAdmission:
    """Issue the typed Owner-input capability for authenticated direct conversation."""

    return AuthenticatedOwnerInputAdmission(
        attestation_id=uuid4(),
        execution_id=execution_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        session_id=session_id,
        ingress_class=JWT_DIRECT_PERSONAL_INGRESS_CLASS,
        auth_type=JWT_AUTH_TYPE,
    )


def validate_provisional_owner_input_admission(
    value: Any,
    *,
    execution_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID | None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Owner-input admission must be an object")
    if value.get("contract") != OWNER_INPUT_ATTESTATION_CONTRACT:
        raise ValueError("Unsupported Owner-input admission contract")
    if value.get("version") != OWNER_INPUT_ATTESTATION_VERSION:
        raise ValueError("Unsupported Owner-input admission version")
    if value.get("state") != OWNER_INPUT_ATTESTATION_STATE_PROVISIONAL:
        raise ValueError("Owner-input admission is not provisional")
    if value.get("ingress_class") not in {
        JWT_ASYNC_EXECUTION_INGRESS_CLASS,
        JWT_DIRECT_PERSONAL_INGRESS_CLASS,
    } or value.get("auth_type") != JWT_AUTH_TYPE:
        raise ValueError("Owner-input admission is not from an authenticated JWT execution ingress")
    if value.get("expected_actor_kind") != EXPECTED_ACTOR_KIND:
        raise ValueError("Owner-input admission actor kind is invalid")
    if value.get("expected_actor_origin") != EXPECTED_ACTOR_ORIGIN:
        raise ValueError("Owner-input admission actor origin is invalid")
    if value.get("expected_source") != EXPECTED_SOURCE:
        raise ValueError("Owner-input admission source is invalid")
    _uuid_text(value.get("attestation_id"), field="attestation_id")

    expected = {
        "execution_id": _uuid_text(execution_id, field="execution_id"),
        "user_id": _uuid_text(user_id, field="user_id"),
        "ai_instance_id": _uuid_text(ai_instance_id, field="ai_instance_id"),
        "session_id": _uuid_text(session_id, field="session_id") if session_id is not None else None,
    }
    for field, expected_value in expected.items():
        actual = value.get(field)
        if actual is not None:
            actual = _uuid_text(actual, field=field)
        if actual != expected_value:
            raise ValueError(f"Owner-input admission {field} binding mismatch")
    return clone_json_value(value)


def finalize_owner_input_attestation(
    provisional: Any,
    *,
    execution_id: UUID,
    message_id: UUID,
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    canonical_content: Any,
) -> dict[str, Any]:
    provisional_session = None
    if isinstance(provisional, dict) and provisional.get("session_id") is not None:
        provisional_session = session_id
    validated = validate_provisional_owner_input_admission(
        provisional,
        execution_id=execution_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        session_id=provisional_session,
    )
    if validated.get("session_id") is None:
        validated["session_id"] = str(session_id)
    elif validated.get("session_id") != str(session_id):
        raise ValueError("Owner-input admission session_id binding mismatch")
    if "message_id" in validated or "content_sha256" in validated:
        raise ValueError("Owner-input admission contains finalized-only fields")
    validated.update(
        state=OWNER_INPUT_ATTESTATION_STATE_FINALIZED,
        message_id=str(message_id),
        content_sha256=canonical_persisted_content_digest(canonical_content),
    )
    return validated


def validate_finalized_owner_input_attestation(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Finalized Owner-input attestation must be an object")
    if value.get("state") != OWNER_INPUT_ATTESTATION_STATE_FINALIZED:
        raise ValueError("Owner-input attestation is not finalized")
    session_id = UUID(_uuid_text(value.get("session_id"), field="session_id"))
    validated = validate_provisional_owner_input_admission(
        {**value, "state": OWNER_INPUT_ATTESTATION_STATE_PROVISIONAL},
        execution_id=UUID(_uuid_text(value.get("execution_id"), field="execution_id")),
        user_id=UUID(_uuid_text(value.get("user_id"), field="user_id")),
        ai_instance_id=UUID(_uuid_text(value.get("ai_instance_id"), field="ai_instance_id")),
        session_id=session_id,
    )
    validated["state"] = OWNER_INPUT_ATTESTATION_STATE_FINALIZED
    validated["message_id"] = _uuid_text(value.get("message_id"), field="message_id")
    digest = str(value.get("content_sha256") or "")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError("Owner-input attestation content digest is invalid")
    validated["content_sha256"] = digest
    return validated


def build_finalized_owner_input_boundary(value: Any) -> dict[str, Any]:
    return clone_json_value(validate_finalized_owner_input_attestation(value))


async def verify_finalized_owner_input_attestation_for_delegation(
    db: Any,
    *,
    boundary: Any,
    context_user_id: UUID,
    context_ai_instance_id: UUID,
    context_session_id: UUID,
    context_execution_id: UUID,
) -> dict[str, Any]:
    """Re-verify the transmitted boundary against both durable authorities."""

    from sqlalchemy import select

    from kait_os_main.core.common.message_actor import get_actor_metadata
    from kait_os_main.core.orchestration.graph.execution.context_keys import (
        REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY,
    )
    from kait_os_main.db_models.chat_memory import ChatMessage
    from kait_os_main.db_models.execution_state import ExecutionState

    finalized = validate_finalized_owner_input_attestation(boundary)
    expected_context = {
        "user_id": str(context_user_id),
        "ai_instance_id": str(context_ai_instance_id),
        "session_id": str(context_session_id),
        "execution_id": str(context_execution_id),
    }
    for field, expected in expected_context.items():
        if finalized.get(field) != expected:
            raise ValueError(f"Owner-input boundary {field} does not match delegation context")

    execution_state = await db.get(ExecutionState, context_execution_id)
    if execution_state is None:
        raise ValueError("Owner-input boundary execution does not exist")
    if execution_state.user_id != context_user_id:
        raise ValueError("Owner-input boundary execution user_id mismatch")
    if execution_state.ai_instance_id != context_ai_instance_id:
        raise ValueError("Owner-input boundary execution ai_instance_id mismatch")
    if execution_state.session_id != context_session_id:
        raise ValueError("Owner-input boundary execution session_id mismatch")

    input_data = execution_state.input_data if isinstance(execution_state.input_data, dict) else {}
    server_owned_state = input_data.get(REQUEST_SERVER_OWNED_PIPELINE_STATE_KEY)
    if not isinstance(server_owned_state, dict):
        raise ValueError("Owner-input boundary execution attestation is missing")
    persisted_execution_attestation = server_owned_state.get(OWNER_INPUT_ATTESTATION_PIPELINE_KEY)
    if persisted_execution_attestation != finalized:
        raise ValueError("Owner-input boundary does not match execution storage")
    execution_metadata = input_data.get("metadata") if isinstance(input_data.get("metadata"), dict) else {}
    if str(input_data.get("source") or "") != EXPECTED_SOURCE:
        raise ValueError("Owner-input boundary execution source is invalid")
    if str(execution_metadata.get("source") or "") != EXPECTED_SOURCE:
        raise ValueError("Owner-input boundary execution metadata source is invalid")

    message_id = UUID(finalized["message_id"])
    message = (
        await db.execute(select(ChatMessage).where(ChatMessage.message_id == message_id))
    ).scalar_one_or_none()
    if message is None:
        raise ValueError("Owner-input boundary message does not exist")
    if message.sender_type != "user":
        raise ValueError("Owner-input boundary message is not a user row")
    if message.user_id != context_user_id:
        raise ValueError("Owner-input boundary message user_id mismatch")
    if message.ai_instance_id != context_ai_instance_id:
        raise ValueError("Owner-input boundary message ai_instance_id mismatch")
    if message.session_id != context_session_id:
        raise ValueError("Owner-input boundary message session_id mismatch")

    message_metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
    if message_metadata.get(OWNER_INPUT_ATTESTATION_METADATA_KEY) != finalized:
        raise ValueError("Owner-input boundary does not match message storage")
    actor = get_actor_metadata(message_metadata)
    if not isinstance(actor, dict):
        raise ValueError("Owner-input boundary message actor is missing")
    if actor.get("kind") != EXPECTED_ACTOR_KIND or actor.get("origin") != EXPECTED_ACTOR_ORIGIN:
        raise ValueError("Owner-input boundary message actor is not the human Owner")
    if str(actor.get("id") or "") != str(context_user_id):
        raise ValueError("Owner-input boundary message actor id mismatch")
    if str(actor.get("account_id") or "") != str(context_user_id):
        raise ValueError("Owner-input boundary message actor account mismatch")
    if canonical_persisted_content_digest(message.content) != finalized["content_sha256"]:
        raise ValueError("Owner-input boundary message content digest mismatch")

    return clone_json_value(finalized)
