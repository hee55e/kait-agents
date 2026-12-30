"""Prompt-safe GenerateTask obligation projection.

Durable Generate task truth stays in ``generate_tasks``. This module only builds
compact active/terminal-unread availability metadata for ContextBuilder/runtime
surfaces; it must not project full media result bodies into prompt tails.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import or_, select

from kait_os_main.core.generate_direct.task_contracts import (
    GENERATE_TASK_ACTIVE_STATUSES,
    GENERATE_TASK_TERMINAL_STATUSES,
)
from kait_os_main.db_models.generate_task import GenerateTask
from kait_os_main.utils.text_truncation import truncate_text_middle

GENERATE_TASK_OBLIGATION_STATE_KEY = "unchecked_generate_tasks"
GENERATE_TASK_OBLIGATION_DEFAULT_DISPLAY_LIMIT = 8
GENERATE_TASK_OBLIGATION_MAX_DISPLAY_LIMIT = 20


def _coerce_text(value: Any) -> str:
    return str(value or "").strip()


def _coerce_uuid_text(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    try:
        return str(UUID(text))
    except (TypeError, ValueError):
        return text


def _truncate_single_line(value: Any, *, max_chars: int = 180) -> str:
    text = " ".join(_coerce_text(value).split())
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return " ".join(truncate_text_middle(text, max_chars=max_chars).split())


def _is_record(value: Any) -> bool:
    return isinstance(value, dict)


def _request_prompt_summary(request_payload: Any) -> str:
    if not _is_record(request_payload):
        return ""
    return _truncate_single_line(
        request_payload.get("prompt")
        or request_payload.get("summary")
        or request_payload.get("label")
        or request_payload.get("transform"),
        max_chars=180,
    )


def _build_projection_status(*, status: str, result_seen_at: Any) -> str | None:
    if status in GENERATE_TASK_ACTIVE_STATUSES:
        return "processing"
    if status not in GENERATE_TASK_TERMINAL_STATUSES:
        return "processing_stale"
    if result_seen_at:
        return None
    if status == "completed":
        return "completed_unseen"
    if status in {"failed", "timeout"}:
        return "failed_unseen"
    return "terminal_unseen"


def _result_notification_for_status(status: str) -> dict[str, Any] | None:
    if status == "completed_unseen":
        return {
            "semantics": "generate_terminal_result_available_fetch_required",
            "result_available": True,
            "result_owner": "generate_tasks.result_payload",
            "fetch_action": "generate.get_task",
        }
    if status in {"failed_unseen", "terminal_unseen"}:
        return {
            "semantics": "generate_terminal_status_available_fetch_required",
            "result_available": False,
            "result_owner": "generate_tasks.error_info_or_status",
            "fetch_action": "generate.get_task",
        }
    return None


def project_generate_task_obligation_from_state(
    task: Any,
    *,
    include_seen_terminal: bool = False,
) -> dict[str, Any] | None:
    """Project one GenerateTask row into compact prompt-safe obligation metadata."""

    storage_status = _coerce_text(getattr(task, "status", "")).lower()
    if storage_status in GENERATE_TASK_TERMINAL_STATUSES and getattr(task, "result_seen_at", None) and not include_seen_terminal:
        return None
    status = _build_projection_status(status=storage_status, result_seen_at=getattr(task, "result_seen_at", None))
    if status is None:
        return None

    created_at = getattr(task, "created_at", None)
    updated_at = getattr(task, "updated_at", None)
    completed_at = getattr(task, "completed_at", None)
    request_payload = getattr(task, "request_payload", None)
    item: dict[str, Any] = {
        "task_id": _coerce_uuid_text(getattr(task, "task_id", "")),
        "status": status,
        "storage_status": storage_status,
        "transform": _coerce_text(getattr(task, "transform", "")),
        "route_id": _coerce_text(getattr(task, "route_id", "")),
        "selected_engine_id": _coerce_text(getattr(task, "selected_engine_id", "")),
        "scope": _coerce_text(getattr(task, "scope", "")),
        "session_id": _coerce_uuid_text(getattr(task, "session_id", "")),
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else _coerce_text(created_at),
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else _coerce_text(updated_at),
        "completed_at": completed_at.isoformat() if hasattr(completed_at, "isoformat") else _coerce_text(completed_at),
        "last_checked_at": _coerce_text(getattr(task, "last_checked_at", "")),
        "task_summary": _request_prompt_summary(request_payload) or _coerce_text(getattr(task, "transform", "")),
    }
    provider_status = _coerce_text(getattr(task, "provider_status", ""))
    if provider_status:
        item["provider_status"] = provider_status
    notification = _result_notification_for_status(status)
    if notification is not None:
        notification['fetch_request'] = {
            'action': 'get_task', 'task_id': item['task_id'], 'options': {'view': 'full', 'mark_seen': True},
        }
        item["result_notification"] = notification
    return {key: value for key, value in item.items() if value not in (None, "")}


async def list_unchecked_generate_tasks_for_session(
    *,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    limit: int = GENERATE_TASK_OBLIGATION_DEFAULT_DISPLAY_LIMIT,
    scan_limit: int | None = None,
) -> list[dict[str, Any]]:
    """Return active or terminal-unseen obligations for one session.

    ``scan_limit`` is accepted for older callers. SQL filters acknowledged rows
    before LIMIT, so only display slots, not a larger scan window, are needed.
    """

    if db is None or user_id is None or session_id is None or not callable(getattr(db, "execute", None)):
        return []
    bounded_limit = max(1, min(int(limit or GENERATE_TASK_OBLIGATION_DEFAULT_DISPLAY_LIMIT), GENERATE_TASK_OBLIGATION_MAX_DISPLAY_LIMIT))
    # Column rows never retune a session's live GenerateTask objects or load
    # result/provider snapshots just to render an availability hint.
    task = GenerateTask
    result = await db.execute(
        select(
            task.task_id, task.status, task.result_seen_at, task.created_at, task.updated_at,
            task.completed_at, task.request_payload, task.transform, task.route_id, task.selected_engine_id,
            task.scope, task.session_id, task.last_checked_at, task.provider_status,
        )
        .where(
            task.user_id == user_id, task.session_id == session_id,
            or_(task.result_seen_at.is_(None), task.status.not_in(tuple(GENERATE_TASK_TERMINAL_STATUSES))),
        )
        .order_by(task.created_at.desc(), task.task_id.desc())
        .limit(bounded_limit)
    )
    projected: list[dict[str, Any]] = []
    for row in result.all():
        item = project_generate_task_obligation_from_state(row)
        if item is not None:
            projected.append(item)
    return projected


def render_unchecked_generate_tasks_prompt_block(tasks: list[dict[str, Any]] | None) -> str:
    items = [item for item in (tasks or []) if isinstance(item, dict)]
    if not items:
        return ""

    lines = [
        '<unchecked_generate_tasks scope="current_session" semantics="active_or_terminal_unread_generate_obligation">',
        "  <!-- Availability only. Use fetch_request to retrieve and acknowledge a needed result once. "
        "If already retrieved, acknowledge via get_task with view=summary and mark_seen=true; do not fetch media again. -->",
    ]
    for item in items[:GENERATE_TASK_OBLIGATION_DEFAULT_DISPLAY_LIMIT]:
        attrs: list[tuple[str, str]] = []
        for key in (
            "task_id",
            "status",
            "storage_status",
            "transform",
            "route_id",
            "selected_engine_id",
            "provider_status",
            "created_at",
            "last_checked_at",
        ):
            value = _coerce_text(item.get(key))
            if value:
                attrs.append((key, value))
        attr_text = " ".join(f"{key}={quoteattr(value)}" for key, value in attrs)
        summary = escape(_truncate_single_line(item.get("task_summary"), max_chars=180))
        notification = item.get("result_notification") if isinstance(item.get("result_notification"), dict) else None
        if notification is not None:
            semantics = _coerce_text(notification.get("semantics")) or "generate_terminal_result_available_fetch_required"
            notification_attrs = f"{attr_text} semantics={quoteattr(semantics)}"
            for key in ("result_owner", "fetch_action"):
                value = _coerce_text(notification.get(key))
                if value:
                    notification_attrs += f" {key}={quoteattr(value)}"
            if bool(notification.get("result_available")):
                notification_attrs += ' result_available="true"'
            lines.append(f"  <generate_result_notification {notification_attrs}>")
            if summary:
                lines.append(f"    <task_summary>{summary}</task_summary>")
            request = notification.get('fetch_request')
            if isinstance(request, dict):
                lines.append('    <fetch_request>' + escape(json.dumps(request, separators=(',', ':'))) + '</fetch_request>')
            lines.append("  </generate_result_notification>")
            continue
        if summary:
            lines.append(f"  <generate_task {attr_text}>{summary}</generate_task>")
        else:
            lines.append(f"  <generate_task {attr_text} />")
    lines.append("</unchecked_generate_tasks>")
    return "\n".join(lines)


__all__ = [
    "GENERATE_TASK_OBLIGATION_STATE_KEY",
    "list_unchecked_generate_tasks_for_session",
    "project_generate_task_obligation_from_state",
    "render_unchecked_generate_tasks_prompt_block",
]
