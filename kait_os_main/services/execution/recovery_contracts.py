from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text


@dataclass(frozen=True, slots=True)
class RecoveredExecutionEventEnvelope:
    """Typed journal-recovery boundary for normalized event payload access."""

    event_type: str | None
    payload: dict[str, Any]
    data: dict[str, Any]
    source: str | None = None
    execution_id: str | None = None
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None
    turn_id: str | None = None
    seq: int | None = None
    created_at: datetime | None = None

    @classmethod
    def from_event(
        cls,
        event: ExecutionEventJournal | dict[str, Any],
        *,
        clone_payload: bool = True,
    ) -> "RecoveredExecutionEventEnvelope":
        """Build an envelope from a journal event.

        ``clone_payload=False`` is for callers that retain nothing by reference:
        they read fields out of ``payload``/``data`` and clone or normalize every
        value they keep. It exists because the snapshot loop cloned 122MB of
        stream-checkpoint payloads (62MB of it a ``projection_coverage_receipt``
        it never reads) only to discard the copy again.
        """
        if isinstance(event, dict):
            raw_payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
            if not isinstance(raw_payload, dict):
                payload: dict[str, Any] = {}
            elif clone_payload:
                payload = clone_json_value(raw_payload)
            else:
                payload = raw_payload
            # ``payload`` is already a private deep copy, so ``data`` can alias its
            # nested object instead of cloning the same subtree a second time.
            # No consumer mutates ``envelope.data``; the detachment contract is
            # against the source event, which ``payload`` already satisfies.
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            payload_seq = payload.get("seq")
            return cls(
                event_type=coerce_optional_text(event.get("event_type") or payload.get("event_type")),
                payload=payload,
                data=data,
                source=coerce_optional_text(event.get("source") or payload.get("source")),
                execution_id=coerce_optional_text(event.get("execution_id") or payload.get("execution_id")),
                session_id=coerce_optional_text(payload.get("session_id")),
                ai_instance_id=coerce_optional_text(payload.get("ai_instance_id")),
                user_id=coerce_optional_text(payload.get("user_id")),
                turn_id=coerce_optional_text(payload.get("turn_id")),
                seq=int(payload_seq) if isinstance(payload_seq, int) else None,
            )

        if not isinstance(event.payload, dict):
            payload = {}
        elif clone_payload:
            payload = clone_json_value(event.payload)
        else:
            payload = event.payload
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return cls(
            event_type=coerce_optional_text(event.event_type) or coerce_optional_text(payload.get("event_type")),
            payload=payload,
            data=data,
            source=coerce_optional_text(getattr(event, "source", None) or payload.get("source")),
            execution_id=coerce_optional_text(getattr(event, "execution_id", None) or payload.get("execution_id")),
            session_id=coerce_optional_text(getattr(event, "session_id", None) or payload.get("session_id")),
            ai_instance_id=coerce_optional_text(getattr(event, "ai_instance_id", None) or payload.get("ai_instance_id")),
            user_id=coerce_optional_text(getattr(event, "user_id", None) or payload.get("user_id")),
            turn_id=coerce_optional_text(getattr(event, "turn_id", None) or payload.get("turn_id")),
            seq=int(event.seq) if isinstance(getattr(event, "seq", None), int) else None,
            created_at=getattr(event, "created_at", None),
        )

    @property
    def metadata(self) -> dict[str, Any]:
        metadata = self.data.get("metadata")
        return clone_json_value(metadata) if isinstance(metadata, dict) and metadata else {}

    @property
    def metadata_raw(self) -> dict[str, Any]:
        """Non-cloning metadata view for deferred consumers.

        The snapshot loop reads metadata on every event but keeps only the last
        one, and that survivor is cloned once by
        ``canonicalize_message_metadata_contract``. Cloning here cost 1,436
        full metadata copies (206ms of the 482ms clone total over 6 journals)
        for values that were then discarded.
        """
        metadata = self.data.get("metadata")
        return metadata if isinstance(metadata, dict) else {}

@dataclass(frozen=True, slots=True)
class RecoveredHistoryRowDraft:
    """Typed recovery result row before compatibility dict emission."""

    message_id: str
    sender_type: str
    role: str
    sender_id: str | None
    sender_name: str | None
    content: Any
    timestamp: str | None
    message_order: int
    processing_time_ms: int | None
    message_metadata: dict[str, Any]
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None

    def to_row_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "sender_type": self.sender_type,
            "role": self.role,
            "sender_id": self.sender_id,
            "sender_name": self.sender_name,
            "content": clone_json_value(self.content),
            "timestamp": self.timestamp,
            "message_order": self.message_order,
            "processing_time_ms": self.processing_time_ms,
            "message_metadata": clone_json_value(self.message_metadata),
            "tool_calls": clone_json_value(self.tool_calls),
            "tool_call_id": self.tool_call_id,
        }


__all__ = ["RecoveredExecutionEventEnvelope", "RecoveredHistoryRowDraft"]
