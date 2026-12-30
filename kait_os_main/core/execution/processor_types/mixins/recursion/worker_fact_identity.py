"""Worker-fact continuation identity and model-context message construction."""

from __future__ import annotations

from hashlib import sha256

from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps


def worker_fact_injection_id(
    *,
    data: dict[str, object],
    tool_call_id: str,
) -> str:
    """Return a restart-stable identity for the durable worker actor input."""

    raw_result_ssot = data.get("result_ssot")
    result_ssot = raw_result_ssot if isinstance(raw_result_ssot, dict) else {}
    ticket_id = worker_fact_ticket_id(data=data)
    result_digest = str(
        data.get("result_digest") or result_ssot.get("result_digest") or ""
    ).strip()
    if not result_digest:
        result_payload = data.get("result")
        if result_payload is None and "output" in data:
            result_payload = data.get("output")
        if result_payload is None and "content" in data:
            result_payload = data.get("content")
        try:
            canonical_result = safe_json_dumps(
                result_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except Exception:
            canonical_result = str(result_payload)
        result_digest = sha256(canonical_result.encode("utf-8")).hexdigest()
    identity_payload = safe_json_dumps(
        {
            "ticket_id": ticket_id or None,
            "tool_call_id": str(tool_call_id or "").strip() or None,
            "result_digest": result_digest or None,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"worker_fact:{sha256(identity_payload.encode('utf-8')).hexdigest()}"


def build_worker_fact_continuation_metadata(
    *,
    data: dict[str, object],
    tool_call_id: str,
) -> dict[str, object]:
    raw_result_ssot = data.get("result_ssot")
    result_ssot = raw_result_ssot if isinstance(raw_result_ssot, dict) else {}
    ticket_id = str(
        data.get("worker_execution_id")
        or data.get("ticket_id")
        or result_ssot.get("worker_execution_id")
        or ""
    ).strip()
    parent_execution_id = str(
        data.get("parent_execution_id")
        or result_ssot.get("parent_execution_id")
        or data.get("execution_id")
        or ""
    ).strip()
    worker_status = str(data.get("worker_status") or data.get("status") or "").strip()
    result_digest = str(
        data.get("result_digest") or result_ssot.get("result_digest") or ""
    ).strip()
    raw_worker_identity = data.get("worker_identity")
    worker_identity = raw_worker_identity if isinstance(raw_worker_identity, dict) else None
    return {
        "source": "worker_fact_terminal_parent_continuation",
        "projection_kind": "worker_fact_actor_input",
        "projection_source": "worker_fact_terminal_parent_continuation",
        "injection_id": worker_fact_injection_id(
            data=data,
            tool_call_id=tool_call_id,
        ),
        "ticket_id": ticket_id or None,
        "tool_call_id": str(tool_call_id or "").strip() or None,
        "result_digest": result_digest or None,
        "event_type": "worker_terminal",
        "actor": {
            "kind": "worker_fact",
            "origin": "worker_fact_terminal_parent_continuation",
            "id": ticket_id or None,
            "account_id": None,
            "name": "ai_network worker_fact",
        },
        "worker_fact_terminal_parent_continuation": {
            "event_type": "worker_terminal",
            "parent_execution_id": parent_execution_id or None,
            "worker_execution_id": ticket_id or None,
            "worker_status": worker_status or None,
            "ticket_id": ticket_id or None,
            "tool_call_id": str(tool_call_id or "").strip() or None,
            "result_digest": result_digest or None,
            "result_ssot": clone_json_value(result_ssot) if result_ssot else None,
            "worker_identity": clone_json_value(worker_identity) if worker_identity else None,
            "idempotency_owner": "worker_fact_result_ssot",
        },
        "worker_fact_continuation": True,
        "worker_fact_result_ssot": clone_json_value(result_ssot) if result_ssot else None,
        "worker_fact_result_digest": result_digest or None,
        "is_meta": True,
        "visibility": "model_context",
        "user_visible_projection": False,
    }


def build_worker_fact_continuation_message(
    *,
    data: dict[str, object],
    tool_call_id: str,
    tool_result_content: object,
) -> Message:
    from kait_os_main.core.execution.worker_fact_prompt import (
        build_terminal_parent_worker_fact_continuation_user_message,
    )

    worker_fact_payload = clone_json_value(data)
    if isinstance(worker_fact_payload, dict):
        worker_fact_payload.setdefault("tool_call_id", tool_call_id)
        worker_fact_payload.setdefault("result", clone_json_value(tool_result_content))
        worker_fact_payload.setdefault("delivery_mode", "live_steering")
    else:
        worker_fact_payload = {
            "tool_call_id": tool_call_id,
            "result": clone_json_value(tool_result_content),
            "delivery_mode": "live_steering",
        }
    return Message.user(
        build_terminal_parent_worker_fact_continuation_user_message(
            worker_fact_data=worker_fact_payload
        ),
        metadata=build_worker_fact_continuation_metadata(
            data=data,
            tool_call_id=tool_call_id,
        ),
    )


def worker_fact_ticket_id(*, data: dict[str, object]) -> str:
    """Resolve the delegated ticket identically for replay and delivery markers."""

    raw_result_ssot = data.get("result_ssot")
    result_ssot = raw_result_ssot if isinstance(raw_result_ssot, dict) else {}
    return str(
        data.get("worker_execution_id")
        or data.get("ticket_id")
        or result_ssot.get("worker_execution_id")
        or result_ssot.get("ticket_id")
        or ""
    ).strip()


def worker_fact_identity(
    *,
    data: dict[str, object],
    tool_call_id: str,
) -> dict[str, str | None]:
    raw_result_ssot = data.get("result_ssot")
    result_ssot = raw_result_ssot if isinstance(raw_result_ssot, dict) else {}
    ticket_id = worker_fact_ticket_id(data=data)
    result_digest = str(
        data.get("result_digest") or result_ssot.get("result_digest") or ""
    ).strip()
    return {
        "ticket_id": ticket_id or None,
        "tool_call_id": str(tool_call_id or "").strip() or None,
        "result_digest": result_digest or None,
    }


def message_matches_worker_fact_identity(
    message: object,
    *,
    identity: dict[str, str | None],
) -> bool:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict):
        return False
    source = str(metadata.get("source") or "").strip()
    projection_source = str(metadata.get("projection_source") or "").strip()
    projection_kind = str(metadata.get("projection_kind") or "").strip()
    if (
        source == "worker_fact_terminal_parent_continuation"
        or projection_source == "worker_fact_terminal_parent_continuation"
        or projection_kind == "worker_fact_actor_input"
    ):
        raw_continuation = metadata.get("worker_fact_terminal_parent_continuation")
        continuation = raw_continuation if isinstance(raw_continuation, dict) else {}
        tool_call_id = identity.get("tool_call_id")
        if tool_call_id and str(
            continuation.get("tool_call_id") or metadata.get("tool_call_id") or ""
        ).strip() != tool_call_id:
            return False
        ticket_id = identity.get("ticket_id")
        if ticket_id and str(
            continuation.get("ticket_id") or metadata.get("ticket_id") or ""
        ).strip() != ticket_id:
            return False
        result_digest = identity.get("result_digest")
        stored_digest = str(
            continuation.get("result_digest")
            or metadata.get("worker_fact_result_digest")
            or metadata.get("result_digest")
            or ""
        ).strip()
        if result_digest and stored_digest and stored_digest != result_digest:
            return False
        return True

    if source != "execution_event_journal.worker_fact":
        return False
    if metadata.get("projection_kind") not in {
        "worker_fact_tool_result",
        "worker_fact_model_context_recovery",
    }:
        return False
    tool_call_id = identity.get("tool_call_id")
    if tool_call_id and str(metadata.get("tool_call_id") or "").strip() != tool_call_id:
        return False
    ticket_id = identity.get("ticket_id")
    if ticket_id and str(metadata.get("ticket_id") or "").strip() != ticket_id:
        return False
    result_digest = identity.get("result_digest")
    stored_digest = str(metadata.get("result_digest") or "").strip()
    return not (result_digest and stored_digest and stored_digest != result_digest)


__all__ = [
    "build_worker_fact_continuation_message",
    "build_worker_fact_continuation_metadata",
    "message_matches_worker_fact_identity",
    "worker_fact_identity",
    "worker_fact_injection_id",
    "worker_fact_ticket_id",
]
