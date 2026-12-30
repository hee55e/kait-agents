"""Runtime-only projection of committed evidence into a restart capsule message.

The execution journal remains the durable authority.  This module only keeps a
bounded, deduplicated model-context projection for an explicitly opted-in
continuity run.  It intentionally does nothing for ordinary recursion runs and
never creates a new message between an assistant tool call and its tool result.
"""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from hashlib import sha256
from typing import TypeAlias

from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import (
    JSONValue,
    safe_json_dumps,
    to_bounded_json_compatible,
)

MessageCarrier: TypeAlias = Message | dict[str, object]
ProjectionDelta: TypeAlias = dict[str, JSONValue]

CONTINUITY_ROOT_EXECUTION_ID_KEY = "continuity_root_execution_id"
CONTINUITY_EVIDENCE_DELTAS_KEY = "continuity_evidence_deltas"
CONTINUITY_EVIDENCE_PROJECTION_SCHEMA = "kait.continuity.evidence_projection.v1"

_PROJECTION_TEXT_PREFIX = "[KAIT continuity evidence projection v1]"
_MAX_DELTAS = 16
_MAX_CONTENT_PREVIEW_CHARS = 2_000
_MAX_PROJECTION_TEXT_CHARS = 16_000


def _normalized_text(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _message_role(message: MessageCarrier) -> str:
    if isinstance(message, dict):
        return str(message.get("role") or "").strip().lower()
    return str(getattr(message, "role", "") or "").strip().lower()


def _message_metadata(message: MessageCarrier) -> dict[str, object] | None:
    if isinstance(message, dict):
        metadata = message.get("metadata")
    else:
        metadata = getattr(message, "metadata", None)
    return metadata if isinstance(metadata, dict) else None


def _message_content(message: MessageCarrier) -> object:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", None)


def _set_message_content(message: MessageCarrier, content: object) -> None:
    if isinstance(message, dict):
        message["content"] = content
    else:
        message.content = content


def _capsule_source_execution_id(metadata: dict[str, object]) -> str | None:
    direct = _normalized_text(
        metadata.get("continuity_root_execution_id")
        or metadata.get("source_execution_id")
    )
    if direct is not None:
        return direct
    capsule = metadata.get("runtime_resume_capsule")
    if not isinstance(capsule, dict):
        return None
    scope = capsule.get("scope")
    if not isinstance(scope, dict):
        return None
    return _normalized_text(scope.get("source_execution_id"))


def _find_projection_message(
    messages: Sequence[MessageCarrier],
    *,
    root_execution_id: str,
) -> tuple[MessageCarrier, dict[str, object]] | None:
    """Find the existing restart-continuation message bound to this root.

    A new message is never inserted because doing so during tool settlement can
    violate provider assistant/tool ordering.  The startup-recovery actor input
    is the only eligible projection carrier.
    """

    for message in messages:
        if _message_role(message) != "user":
            continue
        metadata = _message_metadata(message)
        if metadata is None or not isinstance(
            metadata.get("runtime_resume_capsule"), dict
        ):
            continue
        if _capsule_source_execution_id(metadata) == root_execution_id:
            return message, metadata
    return None


def _canonical_digest(value: object) -> str:
    serialized = safe_json_dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return sha256(serialized).hexdigest()


def _bounded_snapshot(value: object) -> JSONValue:
    return to_bounded_json_compatible(
        value,
        max_depth=8,
        max_items=64,
        max_string_length=_MAX_CONTENT_PREVIEW_CHARS,
    )


def _build_delta(
    *,
    root_execution_id: str,
    execution_id: str,
    kind: str,
    identity: object,
    content: object,
    metadata: object,
) -> ProjectionDelta:
    bounded_identity = _bounded_snapshot(identity)
    bounded_content = _bounded_snapshot(content)
    bounded_metadata = _bounded_snapshot(metadata)
    evidence = {
        "root_execution_id": root_execution_id,
        "execution_id": execution_id,
        "kind": kind,
        "identity": bounded_identity,
        "content": bounded_content,
        "metadata": bounded_metadata,
    }
    return {
        "schema_version": CONTINUITY_EVIDENCE_PROJECTION_SCHEMA,
        **evidence,
        "evidence_digest": _canonical_digest(evidence),
    }


def _project_deltas_into_message(
    *,
    message: MessageCarrier,
    metadata: dict[str, object],
    deltas: list[ProjectionDelta],
) -> None:
    projected_deltas = [dict(delta) for delta in deltas]
    metadata[CONTINUITY_EVIDENCE_DELTAS_KEY] = projected_deltas

    projection_text = (
        f"{_PROJECTION_TEXT_PREFIX}\n"
        "Runtime-only projection; the execution journal remains the durable authority.\n"
        + safe_json_dumps(
            projected_deltas,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    if len(projection_text) > _MAX_PROJECTION_TEXT_CHARS:
        projection_text = (
            projection_text[: _MAX_PROJECTION_TEXT_CHARS - 64]
            + "\n[projection truncated; consult the execution journal]"
        )

    content = _message_content(message)
    if not isinstance(content, list):
        return
    retained_parts = [
        part
        for part in content
        if not (
            isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and part["text"].startswith(_PROJECTION_TEXT_PREFIX)
        )
    ]
    retained_parts.append({"type": "text", "text": projection_text})
    _set_message_content(message, retained_parts)


def apply_continuity_evidence_delta_to_messages(
    *,
    pipeline_state: MutableMapping[str, object] | None,
    messages: list[MessageCarrier],
    explicit_execution_id: object,
    kind: object,
    identity: object,
    content: object,
    metadata: object = None,
) -> bool:
    """Apply one committed evidence delta to an opted-in restart projection.

    Returns ``True`` only when an existing, root-bound restart capsule message
    was changed.  Missing opt-in state, malformed identity, root mismatches, and
    duplicate evidence all fail closed without mutating messages.
    """

    if not isinstance(pipeline_state, MutableMapping) or not isinstance(messages, list):
        return False

    root_execution_id = _normalized_text(
        pipeline_state.get(CONTINUITY_ROOT_EXECUTION_ID_KEY)
    )
    execution_id = _normalized_text(explicit_execution_id)
    normalized_kind = _normalized_text(kind)
    if root_execution_id is None or execution_id is None or normalized_kind is None:
        return False

    target = _find_projection_message(
        messages,
        root_execution_id=root_execution_id,
    )
    if target is None:
        return False
    message, message_metadata = target

    delta = _build_delta(
        root_execution_id=root_execution_id,
        execution_id=execution_id,
        kind=normalized_kind,
        identity=identity,
        content=content,
        metadata=metadata,
    )
    existing = pipeline_state.get(CONTINUITY_EVIDENCE_DELTAS_KEY)
    deltas: list[ProjectionDelta] = [
        dict(item)
        for item in existing
        if isinstance(item, dict)
    ] if isinstance(existing, list) else []
    digest = delta["evidence_digest"]
    if any(item.get("evidence_digest") == digest for item in deltas):
        return False

    deltas.append(delta)
    deltas = deltas[-_MAX_DELTAS:]
    pipeline_state[CONTINUITY_EVIDENCE_DELTAS_KEY] = [
        dict(item) for item in deltas
    ]
    _project_deltas_into_message(
        message=message,
        metadata=message_metadata,
        deltas=deltas,
    )
    return True


__all__ = [
    "CONTINUITY_EVIDENCE_DELTAS_KEY",
    "CONTINUITY_EVIDENCE_PROJECTION_SCHEMA",
    "CONTINUITY_ROOT_EXECUTION_ID_KEY",
    "apply_continuity_evidence_delta_to_messages",
]
