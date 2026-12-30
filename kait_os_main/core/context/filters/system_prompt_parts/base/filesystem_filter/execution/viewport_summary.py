from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from kait_os_main.core.viewport.manager import get_viewport_manager


def extract_active_viewport_ids(pipeline_state: dict[str, Any]) -> set[str]:
    keys = (
        "active_viewport_session_id",
        "active_file_session_id",
        "viewport_session_id",
        "viewport_id",
        "active_session_id",
    )
    values: set[str] = set()

    for key in keys:
        value = pipeline_state.get(key)
        if isinstance(value, str) and value.strip():
            values.add(value.strip())

    viewport = pipeline_state.get("viewport")
    if isinstance(viewport, dict):
        for key in keys:
            value = viewport.get(key)
            if isinstance(value, str) and value.strip():
                values.add(value.strip())

    for key in ("active_viewports", "viewport_ids", "active_sessions"):
        value = pipeline_state.get(key)
        if not isinstance(value, list):
            continue
        for entry in value:
            if isinstance(entry, str) and entry.strip():
                values.add(entry.strip())
    return values


def _preloaded_viewport_summary(pipeline_state: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("viewport_summary", "active_viewport_summary", "viewport_context"):
        value = pipeline_state.get(key) if isinstance(pipeline_state, dict) else None
        if isinstance(value, dict) and isinstance(value.get("sessions"), list):
            return {
                "count": int(value.get("count") if value.get("count") is not None else len(value.get("sessions") or [])),
                "sessions": list(value.get("sessions") or []),
                "active_file_path": value.get("active_file_path"),
                "source": key,
            }
    return None


async def collect_viewport_summary(
    *,
    user_id: UUID | None,
    pipeline_state: dict[str, Any],
    max_sessions: int,
    timeout_seconds: float,
) -> dict[str, Any]:
    preloaded = _preloaded_viewport_summary(pipeline_state)
    if preloaded is not None:
        return preloaded

    active_ids = extract_active_viewport_ids(pipeline_state)
    sessions_payload: list[dict[str, Any]] = []
    active_file_path: str | None = None

    try:
        manager = get_viewport_manager()
        sessions = await asyncio.wait_for(manager.list_sessions(user_id=user_id), timeout=timeout_seconds)
        sorted_sessions = sorted(
            sessions,
            key=lambda session: getattr(session, "updated_at", datetime.min.replace(tzinfo=timezone.utc)),
            reverse=True,
        )

        for session in sorted_sessions[:max_sessions]:
            snapshot = session.get_state_snapshot()
            file_info = snapshot.get("file_info", {}) if isinstance(snapshot, dict) else {}
            state = snapshot.get("state", {}) if isinstance(snapshot, dict) else {}
            is_active = session.session_id in active_ids
            slot_type = getattr(session, "slot_type", "unknown")

            updated_at = snapshot.get("updated_at") if isinstance(snapshot, dict) else None
            if not updated_at:
                raw_updated = getattr(session, "updated_at", None)
                if hasattr(raw_updated, "isoformat"):
                    updated_at = raw_updated.isoformat()
                elif raw_updated is not None:
                    updated_at = str(raw_updated)

            payload: dict[str, Any] = {
                "session_id": str(session.session_id),
                "slot_type": str(slot_type),
                "status": str(getattr(getattr(session, "status", None), "value", "unknown")),
                "is_active": is_active,
                "updated_at": updated_at,
            }
            if slot_type == "file":
                file_path = file_info.get("file_path") or state.get("file_path")
                cursor = file_info.get("cursor") or state.get("cursor") or {}
                payload.update(
                    {
                        "file_path": str(file_path) if file_path else None,
                        "cursor_line": cursor.get("line"),
                        "cursor_column": cursor.get("column"),
                        "readonly": bool(file_info.get("readonly", state.get("readonly", False))),
                        "is_modified": bool(file_info.get("is_modified", state.get("is_modified", False))),
                    }
                )
                if is_active and file_path:
                    active_file_path = str(file_path)

            sessions_payload.append(payload)

        if not active_file_path:
            for item in sessions_payload:
                if item.get("slot_type") == "file" and item.get("file_path"):
                    active_file_path = str(item["file_path"])
                    break

    except Exception as exc:
        reason = "error"
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
            reason = "timeout"
        return {"count": 0, "sessions": [], "active_file_path": None, "reason": reason}

    return {
        "count": len(sessions_payload),
        "sessions": sessions_payload,
        "active_file_path": active_file_path,
    }
