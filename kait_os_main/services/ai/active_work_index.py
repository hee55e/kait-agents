"""Bounded read-only projection of one AI's active work across sessions.

Durable truth remains owned by ExecutionState, PlanningScope, and ChatSession.
This module only joins committed rows into an input-adjacent awareness index; it
never reconciles, locks, flushes, or mutates source state.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.payload_sanitizer import sanitize_text_payload
from kait_os_main.core.context.runtime_planning_state import (
    normalize_runtime_planning_state_for_compaction,
)
from kait_os_main.core.context.session_planning_scope_read_model import (
    planning_scope_freshness_timestamp,
    select_session_planning_scope_records,
)
from kait_os_main.core.execution.session_continuation_contract import runnable_execution_filter_expression
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.db_models.planning_scope import PlanningScope
from kait_os_main.services.execution.liveness_policy import (
    ACTIVE_EXECUTION_STATUSES,
    resolve_stale_transition,
)
from kait_os_main.utils.logger import redact_sensitive_text

_DEFAULT_MAX_SESSIONS = 8
_DEFAULT_EXECUTION_SOURCE_LIMIT = 32
_DEFAULT_PLANNING_SCOPE_SOURCE_LIMIT = 96
_DEFAULT_SESSION_NAME_MAX_CHARS = 120
_DEFAULT_REQUEST_PREVIEW_MAX_CHARS = 140
_DEFAULT_CURRENT_STEP_MAX_CHARS = 240
_DEFAULT_MAX_RENDERED_CHARS = 4000


@dataclass(frozen=True, slots=True)
class ActiveWorkIndexSettings:
    max_sessions: int = _DEFAULT_MAX_SESSIONS
    execution_source_limit: int = _DEFAULT_EXECUTION_SOURCE_LIMIT
    planning_scope_source_limit: int = _DEFAULT_PLANNING_SCOPE_SOURCE_LIMIT
    session_name_max_chars: int = _DEFAULT_SESSION_NAME_MAX_CHARS
    request_preview_max_chars: int = _DEFAULT_REQUEST_PREVIEW_MAX_CHARS
    current_step_max_chars: int = _DEFAULT_CURRENT_STEP_MAX_CHARS
    max_rendered_chars: int = _DEFAULT_MAX_RENDERED_CHARS
    include_request_preview: bool = True

    @classmethod
    def from_mapping(cls, value: Any) -> "ActiveWorkIndexSettings":
        config = value if isinstance(value, dict) else {}
        return cls(
            max_sessions=_bounded_int(config.get("max_sessions"), _DEFAULT_MAX_SESSIONS, 1, 12),
            execution_source_limit=_bounded_int(
                config.get("execution_source_limit"),
                _DEFAULT_EXECUTION_SOURCE_LIMIT,
                8,
                128,
            ),
            planning_scope_source_limit=_bounded_int(
                config.get("planning_scope_source_limit"),
                _DEFAULT_PLANNING_SCOPE_SOURCE_LIMIT,
                16,
                256,
            ),
            session_name_max_chars=_bounded_int(
                config.get("session_name_max_chars"),
                _DEFAULT_SESSION_NAME_MAX_CHARS,
                40,
                200,
            ),
            request_preview_max_chars=_bounded_int(
                config.get("request_preview_max_chars"),
                _DEFAULT_REQUEST_PREVIEW_MAX_CHARS,
                40,
                240,
            ),
            current_step_max_chars=_bounded_int(
                config.get("current_step_max_chars"),
                _DEFAULT_CURRENT_STEP_MAX_CHARS,
                80,
                360,
            ),
            max_rendered_chars=_bounded_int(
                config.get("max_rendered_chars"),
                _DEFAULT_MAX_RENDERED_CHARS,
                1000,
                12000,
            ),
            include_request_preview=_coerce_bool(config.get("include_request_preview"), default=True),
        )


@dataclass(frozen=True, slots=True)
class ActiveWorkItem:
    session_id: UUID
    current: bool
    session_name: str
    plan_title: str | None
    plan_progress: str | None
    status: str
    request_preview: str | None
    current_step: str | None
    last_update: datetime | None


@dataclass(frozen=True, slots=True)
class ActiveWorkIndexSnapshot:
    items: tuple[ActiveWorkItem, ...]
    truncated: bool
    execution_source_truncated: bool
    planning_scope_source_truncated: bool


@dataclass(frozen=True, slots=True)
class _PlanningWork:
    plan_title: str | None
    plan_progress: str | None
    plan_status: str | None
    goal_status: str | None
    current_step: str | None
    updated_at: datetime | None


_EMPTY_SNAPSHOT = ActiveWorkIndexSnapshot(
    items=(),
    truncated=False,
    execution_source_truncated=False,
    planning_scope_source_truncated=False,
)


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, parsed))


def _coerce_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


def _coerce_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _as_utc(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _as_utc(parsed)


def _latest_datetime(*values: Any) -> datetime | None:
    parsed = [item for item in (_parse_timestamp(value) for value in values) if item is not None]
    return max(parsed) if parsed else None


def _sort_datetime(value: Any) -> datetime:
    return _parse_timestamp(value) or datetime.min.replace(tzinfo=UTC)


def _compact_text(value: Any, *, limit: int) -> str | None:
    if value in (None, ""):
        return None
    text = sanitize_text_payload(
        value,
        max_len=max(limit * 2, limit),
        preserve_semantic_text=True,
    )
    text = redact_sensitive_text(text)
    normalized = " ".join(text.split())
    if not normalized:
        return None
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[: max(1, limit - 1)].rstrip()}…"


def _request_preview(state: ExecutionState, *, limit: int) -> str | None:
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, dict):
        return None
    user_message = input_data.get("user_message")
    if user_message in (None, "", []):
        return None
    try:
        text = extract_text(ensure_ucf(user_message))
    except Exception:
        return None
    return _compact_text(text, limit=limit)


def _execution_sort_key(state: ExecutionState) -> tuple[int, datetime, str]:
    status = str(getattr(state, "status", "") or "").strip().lower()
    return (
        1 if status == ExecutionStatus.RUNNING else 0,
        _sort_datetime(getattr(state, "updated_at", None)),
        str(getattr(state, "execution_id", "") or ""),
    )


def _execution_cursor(state: ExecutionState, *, limit: int) -> str | None:
    node = _compact_text(getattr(state, "current_node_id", None), limit=max(40, limit // 2))
    try:
        current_step = int(getattr(state, "current_step", 0) or 0)
    except (TypeError, ValueError):
        current_step = 0
    try:
        total_steps = int(getattr(state, "total_steps", 0) or 0)
    except (TypeError, ValueError):
        total_steps = 0

    step_text = None
    if current_step > 0 and total_steps > 0:
        step_text = f"execution step {current_step}/{total_steps}"
    elif current_step > 0:
        step_text = f"execution step {current_step}"

    if node and step_text:
        return _compact_text(f"{node} ({step_text})", limit=limit)
    return _compact_text(node or step_text, limit=limit)


def _execution_status(rows: list[ExecutionState]) -> str | None:
    running = sum(
        1
        for row in rows
        if str(getattr(row, "status", "") or "").strip().lower() == ExecutionStatus.RUNNING
    )
    pending = sum(
        1
        for row in rows
        if str(getattr(row, "status", "") or "").strip().lower() == ExecutionStatus.PENDING
    )
    parts: list[str] = []
    if running:
        parts.append(f"running({running})")
    if pending:
        parts.append(f"pending({pending})")
    return f"execution:{','.join(parts)}" if parts else None


def _planning_work_for_session(
    records: list[PlanningScope],
    *,
    plan_title_max_chars: int,
    current_step_max_chars: int,
) -> _PlanningWork | None:
    if not records:
        return None

    selection = select_session_planning_scope_records(records)
    selected_plan_record = selection.plan_record
    selected_goal_record = selection.goal_record

    plan_state = normalize_runtime_planning_state_for_compaction(
        getattr(selected_plan_record, "plan_data", None) if selected_plan_record is not None else None
    )
    goal_state = normalize_runtime_planning_state_for_compaction(
        getattr(selected_goal_record, "plan_data", None) if selected_goal_record is not None else None
    )

    active_plan = plan_state.get("active_plan") if isinstance(plan_state, dict) else None
    active_goal = goal_state.get("active_goal") if isinstance(goal_state, dict) else None
    if not isinstance(active_plan, dict):
        active_plan = None
    if not isinstance(active_goal, dict):
        active_goal = None
    if active_plan is None and active_goal is None:
        return None

    plan_title = None
    plan_progress = None
    current_step = None
    if active_plan is not None:
        plan_title = _compact_text(
            active_plan.get("title"),
            limit=plan_title_max_chars,
        )
        raw_current_step = active_plan.get("current_step")
        if isinstance(raw_current_step, dict):
            current_step = _compact_text(
                raw_current_step.get("text"),
                limit=current_step_max_chars,
            )
            steps = active_plan.get("steps")
            try:
                current_index = int(raw_current_step.get("index"))
                total_steps = int(steps.get("total")) if isinstance(steps, dict) else 0
            except (TypeError, ValueError):
                current_index = -1
                total_steps = 0
            if 0 <= current_index < total_steps:
                plan_progress = f"{current_index + 1}/{total_steps}"

    return _PlanningWork(
        plan_title=plan_title,
        plan_progress=plan_progress,
        plan_status=(
            str(active_plan.get("status") or "active").strip().lower()
            if active_plan is not None
            else None
        ),
        goal_status=(
            str(active_goal.get("status") or "active").strip().lower()
            if active_goal is not None
            else None
        ),
        current_step=current_step,
        updated_at=_latest_datetime(
            planning_scope_freshness_timestamp(selected_plan_record),
            planning_scope_freshness_timestamp(selected_goal_record),
        ),
    )


async def _load_active_executions(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    limit: int,
) -> list[ExecutionState]:
    stmt = (
        select(ExecutionState)
        .where(
            ExecutionState.user_id == user_id,
            ExecutionState.ai_instance_id == ai_instance_id,
            ExecutionState.session_id.is_not(None),
            ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
            runnable_execution_filter_expression(),
        )
        .order_by(ExecutionState.updated_at.desc(), ExecutionState.execution_id.desc())
        .limit(limit + 1)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _load_session_planning_scopes(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    limit: int,
) -> list[PlanningScope]:
    # `scope_key` selects the session namespace only; typed FK columns own
    # identity and grouping. The UUID text inside the key is never reparsed at
    # runtime. Legacy/mismatched rows are repaired by the migration contract.
    stmt = (
        select(PlanningScope)
        .where(
            PlanningScope.user_id == user_id,
            PlanningScope.scope_key.like("session:%"),
            PlanningScope.ai_instance_id == ai_instance_id,
            PlanningScope.session_id.is_not(None),
        )
        .order_by(PlanningScope.updated_at.desc(), PlanningScope.scope_key.desc())
        .limit(limit + 1)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _load_owned_sessions(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    session_ids: set[UUID],
) -> dict[UUID, ChatSession]:
    if not session_ids:
        return {}
    stmt = select(ChatSession).where(
        ChatSession.session_id.in_(list(session_ids)),
        ChatSession.user_id == user_id,
        ChatSession.ai_instance_id == ai_instance_id,
    )
    result = await db.execute(stmt)
    return {row.session_id: row for row in result.scalars().all()}


def _drop_stale_executions(rows: list[ExecutionState], *, now: datetime) -> list[ExecutionState]:
    active: list[ExecutionState] = []
    for row in rows:
        stale_status, _reason = resolve_stale_transition(
            status=getattr(row, "status", None),
            created_at=_as_utc(getattr(row, "created_at", None)),
            started_at=_as_utc(getattr(row, "started_at", None)),
            updated_at=_as_utc(getattr(row, "updated_at", None)),
            input_data=getattr(row, "input_data", None),
            now=now,
        )
        if stale_status is None:
            active.append(row)
    return active


def _compose_status(
    executions: list[ExecutionState],
    planning: _PlanningWork | None,
) -> str:
    parts: list[str] = []
    execution_status = _execution_status(executions)
    if execution_status:
        parts.append(execution_status)
    if planning is not None and planning.plan_status:
        parts.append(f"plan:{planning.plan_status}")
    if planning is not None and planning.goal_status:
        parts.append(f"goal:{planning.goal_status}")
    return "; ".join(parts) or "active"


def _build_work_item(
    *,
    session: ChatSession,
    executions: list[ExecutionState],
    planning: _PlanningWork | None,
    current_session_id: UUID | None,
    current_execution_id: UUID | None,
    settings: ActiveWorkIndexSettings,
) -> ActiveWorkItem:
    is_current = current_session_id is not None and session.session_id == current_session_id
    non_self_executions = [
        row
        for row in executions
        if current_execution_id is None
        or _coerce_uuid(getattr(row, "execution_id", None)) != current_execution_id
    ]
    preview_row = max(non_self_executions, key=_execution_sort_key) if non_self_executions else None
    cursor_row = max(executions, key=_execution_sort_key) if executions else None

    plan_title = planning.plan_title if planning is not None else None
    plan_progress = planning.plan_progress if planning is not None else None

    # A titled plan must not suppress the other identity signals. Previously
    # plan_title being present hid request_preview, current_step and even
    # session_name, so a plan-only session index made every other session look
    # like an unnamed plan. The budget was never the constraint.
    request_preview = None
    if settings.include_request_preview and preview_row is not None:
        request_preview = _request_preview(
            preview_row,
            limit=settings.request_preview_max_chars,
        )

    current_step = planning.current_step if planning is not None else None
    if current_step is None and cursor_row is not None:
        current_step = _execution_cursor(
            cursor_row,
            limit=settings.current_step_max_chars,
        )

    session_name = _compact_text(
        getattr(session, "name", None),
        limit=settings.session_name_max_chars,
    ) or ("Current session" if is_current else "Untitled session")

    execution_updates = [getattr(row, "updated_at", None) for row in executions]
    last_update = _latest_datetime(
        *execution_updates,
        planning.updated_at if planning is not None else None,
        getattr(session, "updated_at", None),
    )

    return ActiveWorkItem(
        session_id=session.session_id,
        current=is_current,
        session_name=session_name,
        plan_title=plan_title,
        plan_progress=plan_progress,
        status=_compose_status(executions, planning),
        request_preview=request_preview,
        current_step=current_step,
        last_update=last_update,
    )


async def build_ai_active_work_index(
    db: AsyncSession,
    *,
    user_id: UUID | str | None,
    ai_instance_id: UUID | str | None,
    current_session_id: UUID | str | None,
    current_execution_id: UUID | str | None = None,
    settings: ActiveWorkIndexSettings | None = None,
    now: datetime | None = None,
) -> ActiveWorkIndexSnapshot:
    """Read committed active work for exactly one user+AI identity.

    Invalid or missing identity fails closed before issuing a query. Source queries
    and rendered sessions are separately bounded so the filter cannot become a
    full history projection.
    """

    resolved_user_id = _coerce_uuid(user_id)
    resolved_ai_instance_id = _coerce_uuid(ai_instance_id)
    if resolved_user_id is None or resolved_ai_instance_id is None:
        return _EMPTY_SNAPSHOT

    resolved_current_session_id = _coerce_uuid(current_session_id)
    if current_session_id not in (None, "") and resolved_current_session_id is None:
        return _EMPTY_SNAPSHOT
    resolved_current_execution_id = _coerce_uuid(current_execution_id)
    if current_execution_id not in (None, "") and resolved_current_execution_id is None:
        resolved_current_execution_id = None

    selected_settings = settings or ActiveWorkIndexSettings()
    now_ts = _as_utc(now) or datetime.now(UTC)

    execution_rows = await _load_active_executions(
        db,
        user_id=resolved_user_id,
        ai_instance_id=resolved_ai_instance_id,
        limit=selected_settings.execution_source_limit,
    )
    execution_source_truncated = len(execution_rows) > selected_settings.execution_source_limit
    execution_rows = execution_rows[: selected_settings.execution_source_limit]
    execution_rows = _drop_stale_executions(execution_rows, now=now_ts)

    planning_rows = await _load_session_planning_scopes(
        db,
        user_id=resolved_user_id,
        ai_instance_id=resolved_ai_instance_id,
        limit=selected_settings.planning_scope_source_limit,
    )
    planning_scope_source_truncated = (
        len(planning_rows) > selected_settings.planning_scope_source_limit
    )
    planning_rows = planning_rows[: selected_settings.planning_scope_source_limit]

    executions_by_session: dict[UUID, list[ExecutionState]] = defaultdict(list)
    for row in execution_rows:
        session_uuid = _coerce_uuid(getattr(row, "session_id", None))
        if session_uuid is not None:
            executions_by_session[session_uuid].append(row)

    planning_by_session: dict[UUID, list[PlanningScope]] = defaultdict(list)
    for row in planning_rows:
        session_uuid = _coerce_uuid(getattr(row, "session_id", None))
        if session_uuid is not None:
            planning_by_session[session_uuid].append(row)

    candidate_session_ids = set(executions_by_session) | set(planning_by_session)
    owned_sessions = await _load_owned_sessions(
        db,
        user_id=resolved_user_id,
        ai_instance_id=resolved_ai_instance_id,
        session_ids=candidate_session_ids,
    )

    items: list[ActiveWorkItem] = []
    for session_uuid, session in owned_sessions.items():
        executions = executions_by_session.get(session_uuid, [])
        planning = _planning_work_for_session(
            planning_by_session.get(session_uuid, []),
            plan_title_max_chars=selected_settings.session_name_max_chars,
            current_step_max_chars=selected_settings.current_step_max_chars,
        )
        if not executions and planning is None:
            continue
        items.append(
            _build_work_item(
                session=session,
                executions=executions,
                planning=planning,
                current_session_id=resolved_current_session_id,
                current_execution_id=resolved_current_execution_id,
                settings=selected_settings,
            )
        )

    items.sort(
        key=lambda item: (
            1 if item.current else 0,
            _sort_datetime(item.last_update),
            item.session_name,
        ),
        reverse=True,
    )
    session_truncated = len(items) > selected_settings.max_sessions
    bounded_items = tuple(items[: selected_settings.max_sessions])

    return ActiveWorkIndexSnapshot(
        items=bounded_items,
        truncated=(
            session_truncated
            or execution_source_truncated
            or planning_scope_source_truncated
        ),
        execution_source_truncated=execution_source_truncated,
        planning_scope_source_truncated=planning_scope_source_truncated,
    )


def _render_item(item: ActiveWorkItem) -> str:
    # session_name is always rendered. It is the stable identity of the work
    # item; plan/progress are additional labels, not a replacement for it.
    work_label_attributes = [f"session_name={quoteattr(item.session_name)}"]
    if item.plan_title:
        work_label_attributes.append(f"plan={quoteattr(item.plan_title)}")
    if item.plan_progress:
        work_label_attributes.append(f"progress={quoteattr(item.plan_progress)}")
    attributes = " ".join(
        [
            f"current={quoteattr('true' if item.current else 'false')}",
            *work_label_attributes,
            f"status={quoteattr(item.status)}",
            *(
                [f"last_update={quoteattr(item.last_update.isoformat())}"]
                if item.last_update is not None
                else []
            ),
        ]
    )
    if not item.request_preview and not item.current_step:
        return f"  <work {attributes} />"

    lines = [f"  <work {attributes}>"]
    if item.request_preview:
        lines.append(f"    <request_preview>{escape(item.request_preview)}</request_preview>")
    if item.current_step:
        lines.append(f"    <current_step>{escape(item.current_step)}</current_step>")
    lines.append("  </work>")
    return "\n".join(lines)


def _render_content(
    items: list[ActiveWorkItem],
    *,
    truncated: bool,
) -> str:
    lines = [
        (
            "<ai_active_work_index schema=\"kait.ai_active_work_index.v1\" "
            f"sessions={quoteattr(str(len(items)))} truncated={quoteattr('true' if truncated else 'false')}>"
        ),
        *[_render_item(item) for item in items],
        (
            "  <boundary>Read-only derived projection. ExecutionState, PlanningScope, and "
            "ChatSession remain authoritative; conversation bodies and raw tool outputs are excluded.</boundary>"
        ),
        "</ai_active_work_index>",
    ]
    return "\n".join(lines)


def render_ai_active_work_index(
    snapshot: ActiveWorkIndexSnapshot,
    *,
    max_chars: int = _DEFAULT_MAX_RENDERED_CHARS,
) -> tuple[str | None, bool]:
    """Render an allowlisted XML projection and enforce the final character cap."""

    if not snapshot.items:
        return None, snapshot.truncated

    limit = max(1000, min(12000, int(max_chars)))
    selected = list(snapshot.items)
    truncated = snapshot.truncated
    while selected:
        content = _render_content(selected, truncated=truncated)
        if len(content) <= limit:
            return content, truncated
        selected.pop()
        truncated = True
    return None, True


async def project_ai_active_work_index(
    db: AsyncSession,
    *,
    user_id: UUID | str | None,
    ai_instance_id: UUID | str | None,
    current_session_id: UUID | str | None,
    current_execution_id: UUID | str | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build the bounded service-owned projection consumed by ContextBuilder.

    The runtime-port result intentionally contains only rendered content and
    allowlisted presentation metadata. Source rows and service dataclasses do
    not cross the core/service dependency-inversion boundary.
    """

    settings = ActiveWorkIndexSettings.from_mapping(config)
    snapshot = await build_ai_active_work_index(
        db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        current_session_id=current_session_id,
        current_execution_id=current_execution_id,
        settings=settings,
    )
    content, render_truncated = render_ai_active_work_index(
        snapshot,
        max_chars=settings.max_rendered_chars,
    )
    if not content:
        return None
    return {
        "content": content,
        "session_count": len(snapshot.items),
        "truncated": snapshot.truncated or render_truncated,
    }


__all__ = [
    "ActiveWorkIndexSettings",
    "ActiveWorkIndexSnapshot",
    "ActiveWorkItem",
    "build_ai_active_work_index",
    "project_ai_active_work_index",
    "render_ai_active_work_index",
]
