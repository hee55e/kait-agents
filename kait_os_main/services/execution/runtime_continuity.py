from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
from typing import Any

from kait_os_main.services.execution.journal_writer import append_execution_event_isolated
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

RUNTIME_CONTINUITY_CHECKPOINT_EVENT = "runtime_continuity_checkpoint"
RUNTIME_CONTINUITY_CHECKPOINT_SCHEMA_VERSION = "runtime_continuity_checkpoint.v1"
RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION = "runtime_resume_capsule.v1"
CANONICAL_JSON_SHA256_SCHEMA_VERSION = "canonical_json_sha256.v1"
_RESTART_SAFE_CHECKPOINT_KINDS = {
    "shutdown_precommit",
    "stream_turn_precommit",
    "restart_precommit",
}


def _normalize_optional_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _required_text(value: Any, *, field_name: str) -> str:
    text = _normalize_optional_text(value)
    if text is None:
        raise ValueError(f"{field_name} is required")
    return text


def _required_seq(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a positive integer")
    try:
        seq = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a positive integer") from exc
    if seq < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return seq


def canonical_runtime_continuity_digest(value: Any) -> str:
    serialized = safe_json_dumps(
        clone_json_value(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return sha256(serialized).hexdigest()


def committed_payload_digest_contract(payload: Mapping[str, Any]) -> dict[str, str]:
    return {
        "schema_version": CANONICAL_JSON_SHA256_SCHEMA_VERSION,
        "algorithm": "sha256",
        "scope": "execution_event_journal.payload",
        "digest": canonical_runtime_continuity_digest(dict(payload)),
    }


def _normalize_request_ref(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("managed restart request_ref is required")
    return {
        "journal_id": _required_text(value.get("journal_id"), field_name="request_ref journal_id"),
        "journal_seq": _required_seq(value.get("journal_seq"), field_name="request_ref journal_seq"),
        "idempotency_key": _required_text(
            value.get("idempotency_key"),
            field_name="request_ref idempotency_key",
        ),
    }


def _assert_committed_payload_digest(
    *,
    checkpoint: Mapping[str, Any],
    committed_payload: Mapping[str, Any],
) -> None:
    observed = checkpoint.get("committed_payload_digest")
    expected = committed_payload_digest_contract(committed_payload)
    if observed != expected:
        raise ValueError("runtime continuity checkpoint committed payload digest mismatch")


def build_runtime_resume_capsule(
    *,
    execution_id: Any,
    turn_id: Any,
    session_id: Any,
    ai_instance_id: Any,
    message_id: Any,
    reason: str,
    interrupt_mode: str,
    checkpoint_id: Any,
    checkpoint_seq: Any,
    managed_restart: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_reason = _normalize_optional_text(reason) or "interrupted"
    capsule = {
        "schema_version": RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION,
        "status": "verification_required",
        "scope": {
            "session_id": _normalize_optional_text(session_id),
            "ai_instance_id": _normalize_optional_text(ai_instance_id),
            "source_execution_id": _normalize_optional_text(execution_id),
            "source_turn_id": _normalize_optional_text(turn_id),
        },
        "provenance": {
            "checkpoint_event_id": _normalize_optional_text(checkpoint_id),
            "checkpoint_seq": int(checkpoint_seq or 0),
            "message_id": _normalize_optional_text(message_id),
        },
        "lost_region": {
            "kind": "stream_tail",
            "description": (
                f"{normalized_reason} interrupted an in-flight streaming turn "
                "after the last durable checkpoint"
            ),
            "must_not_assume": [
                "do not assume the assistant final answer was delivered",
                "do not assume an in-flight tool completed without a durable result",
            ],
        },
        "pending_next_action": {
            "action": "verify_last_live_boundary",
            "requires_verification": True,
        },
        "resume_verification_policy": {
            "mode": "verify_then_continue",
            "rules": [
                "Use only durable committed evidence as fact.",
                "Treat missing stream or tool tail as unknown.",
            ],
        },
        "completion_gate": {
            "state": "open",
            "blocking_reasons": ["restart_resume_verification_required"],
        },
        "interrupt_mode": str(interrupt_mode or "cancel"),
    }
    if managed_restart is not None:
        capsule["managed_restart"] = clone_json_value(dict(managed_restart))
    return capsule


def runtime_resume_capsule_digest(capsule: Mapping[str, Any]) -> str:
    return canonical_runtime_continuity_digest(dict(capsule))


def runtime_continuity_checkpoint_from_committed_row(row: Any) -> dict[str, Any]:
    payload = getattr(row, "payload", None)
    if not isinstance(payload, Mapping):
        raise ValueError("runtime continuity checkpoint row has no committed payload")
    event_type = _required_text(
        getattr(row, "event_type", None) or payload.get("event_type"),
        field_name="checkpoint event_type",
    )
    if event_type != RUNTIME_CONTINUITY_CHECKPOINT_EVENT:
        raise ValueError("journal row is not a runtime continuity checkpoint")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("runtime continuity checkpoint row has no data")
    execution_id = _required_text(
        getattr(row, "execution_id", None) or payload.get("execution_id"),
        field_name="checkpoint execution_id",
    )
    journal_id = _required_text(getattr(row, "journal_id", None), field_name="checkpoint journal_id")
    journal_seq = _required_seq(
        getattr(row, "seq", None) or payload.get("seq"),
        field_name="checkpoint journal_seq",
    )
    checkpoint = {
        "schema_version": RUNTIME_CONTINUITY_CHECKPOINT_SCHEMA_VERSION,
        "event_type": event_type,
        "kind": _required_text(data.get("kind"), field_name="checkpoint kind"),
        "execution_id": execution_id,
        "turn_id": _normalize_optional_text(
            getattr(row, "turn_id", None) or payload.get("turn_id")
        ),
        "journal_id": journal_id,
        "journal_seq": journal_seq,
        "idempotency_key": _required_text(
            getattr(row, "idempotency_key", None),
            field_name="checkpoint idempotency_key",
        ),
        "message_id": _normalize_optional_text(data.get("message_id")),
        "committed_payload_digest": committed_payload_digest_contract(payload),
    }
    managed_restart = data.get("managed_restart")
    if managed_restart is not None:
        if not isinstance(managed_restart, Mapping):
            raise ValueError("runtime continuity checkpoint managed_restart is invalid")
        binding = clone_json_value(dict(managed_restart))
        request_ref = _normalize_request_ref(binding.get("request_ref"))
        request_seq = request_ref["journal_seq"]
        if request_seq >= journal_seq:
            raise ValueError("managed restart requires request_seq < checkpoint_seq")
        checkpoint["managed_restart"] = binding
        checkpoint["request_ref"] = request_ref
        checkpoint["causal_order"] = {
            "request_seq": request_seq,
            "checkpoint_seq": journal_seq,
        }
    return checkpoint


def rebuild_runtime_resume_capsule_from_checkpoint(
    *,
    checkpoint: Mapping[str, Any],
    committed_payload: Mapping[str, Any],
) -> dict[str, Any]:
    if checkpoint.get("schema_version") != RUNTIME_CONTINUITY_CHECKPOINT_SCHEMA_VERSION:
        raise ValueError("unsupported runtime continuity checkpoint schema version")
    if checkpoint.get("event_type") != RUNTIME_CONTINUITY_CHECKPOINT_EVENT:
        raise ValueError("runtime continuity checkpoint event is invalid")
    _assert_committed_payload_digest(
        checkpoint=checkpoint,
        committed_payload=committed_payload,
    )
    data = committed_payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("runtime continuity checkpoint committed payload has no data")
    execution_id = _required_text(
        checkpoint.get("execution_id"), field_name="checkpoint execution_id"
    )
    if _required_text(
        committed_payload.get("execution_id"), field_name="payload execution_id"
    ) != execution_id:
        raise ValueError("runtime continuity checkpoint execution mismatch")
    checkpoint_seq = _required_seq(
        checkpoint.get("journal_seq"), field_name="checkpoint journal_seq"
    )
    if _required_seq(committed_payload.get("seq"), field_name="payload seq") != checkpoint_seq:
        raise ValueError("runtime continuity checkpoint sequence mismatch")
    managed_restart = checkpoint.get("managed_restart")
    if managed_restart is not None:
        if not isinstance(managed_restart, Mapping) or data.get("managed_restart") != managed_restart:
            raise ValueError("runtime continuity checkpoint managed restart binding mismatch")
        request_ref = _normalize_request_ref(checkpoint.get("request_ref"))
        if request_ref["journal_seq"] >= checkpoint_seq:
            raise ValueError("managed restart requires request_seq < checkpoint_seq")
    return build_runtime_resume_capsule(
        execution_id=execution_id,
        turn_id=checkpoint.get("turn_id"),
        session_id=committed_payload.get("session_id"),
        ai_instance_id=committed_payload.get("ai_instance_id"),
        message_id=data.get("message_id"),
        reason=str(data.get("reason") or "interrupted"),
        interrupt_mode=str(data.get("interrupt_mode") or "cancel"),
        checkpoint_id=checkpoint.get("journal_id"),
        checkpoint_seq=checkpoint_seq,
        managed_restart=(dict(managed_restart) if isinstance(managed_restart, Mapping) else None),
    )


async def append_runtime_continuity_checkpoint(
    *,
    execution_id: Any,
    kind: str,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    turn_id: Any,
    message_id: Any,
    reason: str,
    interrupt_mode: str,
    managed_restart: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_execution_id = _normalize_optional_text(execution_id)
    normalized_kind = str(kind or "").strip()
    if not normalized_execution_id:
        raise ValueError("runtime continuity checkpoint requires execution_id")
    if normalized_kind not in _RESTART_SAFE_CHECKPOINT_KINDS:
        raise ValueError(f"unsupported runtime continuity checkpoint kind: {normalized_kind}")

    normalized_turn_id = _normalize_optional_text(turn_id)
    normalized_message_id = _normalize_optional_text(message_id)
    normalized_reason = _normalize_optional_text(reason) or "interrupted"
    managed_restart_binding = (
        clone_json_value(dict(managed_restart)) if managed_restart is not None else None
    )
    if managed_restart_binding is not None:
        target = managed_restart_binding.get("target_lease")
        if not isinstance(target, Mapping) or _required_text(
            target.get("execution_id"), field_name="managed restart target execution_id"
        ) != normalized_execution_id:
            raise ValueError("managed restart checkpoint belongs to another execution")
        _normalize_request_ref(managed_restart_binding.get("request_ref"))

    checkpoint_data = {
        "kind": normalized_kind,
        "reason": normalized_reason,
        "interrupt_mode": str(interrupt_mode or "cancel"),
        "message_id": normalized_message_id,
        "lost_region": {"kind": "stream_tail", "starts_after_checkpoint": True},
        "pending_next_action": {
            "action": "verify_last_live_boundary",
            "requires_verification": True,
        },
    }
    if managed_restart_binding is not None:
        checkpoint_data["managed_restart"] = clone_json_value(managed_restart_binding)
    idempotency_key = ":".join(
        (
            "runtime_continuity",
            normalized_kind,
            normalized_turn_id or "no-turn",
            normalized_message_id or "draft",
            normalized_reason,
            (
                str(
                    managed_restart_binding.get("member_request_digest")
                    or managed_restart_binding.get("request_digest")
                    or ""
                )
                if managed_restart_binding is not None
                else "unmanaged"
            ),
        )
    )
    row = await append_execution_event_isolated(
        execution_id=normalized_execution_id,
        event_type=RUNTIME_CONTINUITY_CHECKPOINT_EVENT,
        source="conversation_runtime_continuity",
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=normalized_turn_id,
        data=checkpoint_data,
        idempotency_key=idempotency_key,
    )
    committed_payload = getattr(row, "payload", None)
    if not isinstance(committed_payload, Mapping):
        raise ValueError("runtime continuity checkpoint committed row omitted payload")
    checkpoint = runtime_continuity_checkpoint_from_committed_row(row)
    capsule = rebuild_runtime_resume_capsule_from_checkpoint(
        checkpoint=checkpoint,
        committed_payload=committed_payload,
    )
    return {
        "durable_checkpoint_event": checkpoint,
        "durable_checkpoint_payload": clone_json_value(dict(committed_payload)),
        "runtime_resume_capsule": capsule,
    }


__all__ = [
    "CANONICAL_JSON_SHA256_SCHEMA_VERSION",
    "RUNTIME_CONTINUITY_CHECKPOINT_EVENT",
    "RUNTIME_CONTINUITY_CHECKPOINT_SCHEMA_VERSION",
    "RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION",
    "append_runtime_continuity_checkpoint",
    "build_runtime_resume_capsule",
    "canonical_runtime_continuity_digest",
    "committed_payload_digest_contract",
    "rebuild_runtime_resume_capsule_from_checkpoint",
    "runtime_continuity_checkpoint_from_committed_row",
    "runtime_resume_capsule_digest",
]
