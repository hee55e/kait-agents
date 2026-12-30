from __future__ import annotations

from typing import Any

from kait_os_main.core.common.events import EventType
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

_MAX_RUNTIME_JOURNAL_PAGE_SIZE = 500


def _journal_row_to_runtime_event(row: Any) -> dict[str, Any]:
    payload = getattr(row, "payload", None)
    normalized_payload = clone_json_value(payload) if isinstance(payload, dict) else {}
    payload_data = normalized_payload.get("data") if isinstance(normalized_payload.get("data"), dict) else {}
    signal_data: dict[str, Any] = {
        "execution_id": str(getattr(row, "execution_id", "") or ""),
        "journal_id": coerce_optional_text(getattr(row, "journal_id", None)),
        "seq": int(getattr(row, "seq", 0) or 0),
        "event_type": str(getattr(row, "event_type", "") or "").strip(),
        "source": coerce_optional_text(getattr(row, "source", None)),
        "idempotency_key": coerce_optional_text(getattr(row, "idempotency_key", None)),
        "projected_message_id": coerce_optional_text(payload_data.get("message_id")),
        "payload": normalized_payload,
    }
    transition_reason = coerce_optional_text(normalized_payload.get("transition_reason"))
    if transition_reason is not None:
        signal_data["transition_reason"] = transition_reason
    return {
        "event": EventType.EXECUTION_JOURNAL_APPEND.value,
        "data": signal_data,
    }


async def read_execution_journal_page(
    *,
    execution_id: str,
    after_seq: int = 0,
    limit: int = _MAX_RUNTIME_JOURNAL_PAGE_SIZE,
    tail_window: bool = False,
    idempotency_key: str | None = None,
) -> list[dict[str, Any]]:
    """Read one isolated ordered execution-journal page for runtime catch-up.

    This service owns the database session and returns the same normalized event
    envelope used by after-commit publication. Core recursion consumes it only
    through the runtime-port facade.
    """

    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        return []
    normalized_after_seq = max(0, int(after_seq or 0))
    normalized_limit = min(max(1, int(limit or 1)), _MAX_RUNTIME_JOURNAL_PAGE_SIZE)
    normalized_idempotency_key = coerce_optional_text(idempotency_key)
    async with AsyncSessionLocal(purpose="execution_journal") as db:
        if normalized_idempotency_key is not None:
            row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                db,
                execution_id=normalized_execution_id,
                idempotency_key=normalized_idempotency_key,
            )
            rows = [row] if row is not None else []
        else:
            rows = await crud_execution_event_journal.list_execution_events(
                db,
                execution_id=normalized_execution_id,
                after_seq=normalized_after_seq if normalized_after_seq > 0 else None,
                limit=normalized_limit,
                tail_window=bool(tail_window),
            )
    return [_journal_row_to_runtime_event(row) for row in rows]


__all__ = ["read_execution_journal_page"]
