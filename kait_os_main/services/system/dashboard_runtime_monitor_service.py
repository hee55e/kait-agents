"""Active runtime monitor service for dashboard admin tooling."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
from threading import Lock
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.token_usage import normalize_usage_payload
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.user import User
from kait_os_main.services.conversation.router import notify_execution_cancellations
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.execution import execution_liveness_reconciliation
from kait_os_main.services.execution.execution_backend import get_inprocess_task
from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)

_TERMINAL_EVENT_TYPES = frozenset(
    {
        "pipeline_end",
        "pipeline_complete",
        "pipeline_interrupted",
        "execution_complete",
        "execution_error",
        "execution_timeout",
        "error",
    }
)
_RUNTIME_RECORD_TTL = timedelta(hours=2)

logger = logging.getLogger(__name__)


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError:
            return None
    return None


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _zero_token_totals() -> dict[str, int]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
    }


def _max_token_totals(
    base: dict[str, int] | None,
    incoming: dict[str, int] | None,
) -> dict[str, int]:
    left = base or _zero_token_totals()
    right = incoming or _zero_token_totals()
    return {
        "input_tokens": max(int(left.get("input_tokens", 0)), int(right.get("input_tokens", 0))),
        "output_tokens": max(int(left.get("output_tokens", 0)), int(right.get("output_tokens", 0))),
        "total_tokens": max(int(left.get("total_tokens", 0)), int(right.get("total_tokens", 0))),
        "cached_tokens": max(int(left.get("cached_tokens", 0)), int(right.get("cached_tokens", 0))),
        "reasoning_tokens": max(int(left.get("reasoning_tokens", 0)), int(right.get("reasoning_tokens", 0))),
    }


def _sum_token_totals(items: list[dict[str, int] | None]) -> dict[str, int]:
    merged = _zero_token_totals()
    for item in items:
        if not isinstance(item, dict):
            continue
        merged["input_tokens"] += int(item.get("input_tokens", 0) or 0)
        merged["output_tokens"] += int(item.get("output_tokens", 0) or 0)
        merged["total_tokens"] += int(item.get("total_tokens", 0) or 0)
        merged["cached_tokens"] += int(item.get("cached_tokens", 0) or 0)
        merged["reasoning_tokens"] += int(item.get("reasoning_tokens", 0) or 0)
    return merged


def _build_budget_snapshot(
    *,
    prompt_budget: int | None,
    used_tokens: int | None,
    remaining_tokens: int | None,
    usage_percent: float | None,
) -> dict[str, Any]:
    return {
        "prompt_budget": prompt_budget,
        "used_tokens": used_tokens,
        "remaining_tokens": remaining_tokens,
        "usage_percent": usage_percent,
    }


def _preview_user_message(value: Any) -> str | None:
    if value in (None, "", []):
        return None
    try:
        text = extract_text(ensure_ucf(value))
    except Exception:
        text = str(value)
    normalized = " ".join(str(text or "").split())
    if not normalized:
        return None
    return normalized[:140]


def _user_label(user: User | None, user_id: UUID | str | None) -> str:
    if user is None:
        return str(user_id) if user_id is not None else "unknown"
    for value in (getattr(user, "username", None), getattr(user, "full_name", None), getattr(user, "email", None)):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return str(user_id) if user_id is not None else "unknown"


def _normalize_status_list(statuses: list[str]) -> list[str]:
    order = {"running": 0, "pending": 1, "queued": 2, "streaming": 3}
    unique = {str(status).strip().lower() for status in statuses if str(status).strip()}
    return sorted(unique, key=lambda value: (order.get(value, 99), value))


def _sort_datetime_value(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.min.replace(tzinfo=UTC)


@dataclass(slots=True)
class _RuntimeTokenRecord:
    step: int | None
    iteration: int | None
    totals: dict[str, int]


@dataclass(slots=True)
class _RuntimeExecutionRecord:
    execution_id: str
    session_id: str | None = None
    user_id: str | None = None
    ai_instance_id: str | None = None
    request_preview: str | None = None
    interrupt_mode: str | None = None
    last_event_type: str | None = None
    last_event_at: datetime | None = None
    current_node_id: str | None = None
    current_step: int | None = None
    total_steps: int | None = None
    prompt_budget: int | None = None
    prompt_used_tokens: int | None = None
    prompt_remaining_tokens: int | None = None
    prompt_usage_percent: float | None = None
    latest_iteration: int | None = None
    usage_records: dict[str, _RuntimeTokenRecord] = field(default_factory=dict)
    terminal: bool = False

    def token_totals(self) -> dict[str, int]:
        return _sum_token_totals([item.totals for item in self.usage_records.values()])


class DashboardRuntimeMonitorService:
    """Tracks active execution runtime snapshots for dashboard monitoring."""

    def __init__(self) -> None:
        self._records: dict[str, _RuntimeExecutionRecord] = {}
        self._lock = Lock()

    def observe_execution_start(
        self,
        *,
        execution_id: str,
        session_id: UUID | str | None,
        user_id: UUID | str | None,
        ai_instance_id: UUID | str | None,
        input_data: dict[str, Any] | None,
    ) -> None:
        normalized_id = str(execution_id or "").strip()
        if not normalized_id:
            return
        input_payload = input_data if isinstance(input_data, dict) else {}
        with self._lock:
            record = self._records.get(normalized_id)
            if record is None:
                record = _RuntimeExecutionRecord(execution_id=normalized_id)
                self._records[normalized_id] = record
            record.session_id = str(session_id) if session_id else record.session_id
            record.user_id = str(user_id) if user_id else record.user_id
            record.ai_instance_id = str(ai_instance_id) if ai_instance_id else record.ai_instance_id
            record.request_preview = _preview_user_message(input_payload.get("user_message")) or record.request_preview
            interrupt_mode = input_payload.get("interrupt_mode")
            if isinstance(interrupt_mode, str) and interrupt_mode.strip():
                record.interrupt_mode = interrupt_mode.strip().lower()
            record.terminal = False
            self._prune_locked(active_execution_ids=None)

    def observe_execution_event(self, execution_id: str, event: dict[str, Any] | None) -> None:
        normalized_id = str(execution_id or "").strip()
        if not normalized_id or not isinstance(event, dict):
            return

        event_type = str(event.get("event") or "").strip()
        payload = event.get("data")
        data = payload if isinstance(payload, dict) else {}

        with self._lock:
            record = self._records.get(normalized_id)
            if record is None:
                record = _RuntimeExecutionRecord(execution_id=normalized_id)
                self._records[normalized_id] = record

            record.last_event_type = event_type or record.last_event_type
            record.last_event_at = datetime.now(UTC)

            session_id = data.get("session_id")
            if session_id:
                record.session_id = str(session_id)
            user_id = data.get("user_id")
            if user_id:
                record.user_id = str(user_id)
            ai_instance_id = data.get("ai_instance_id")
            if ai_instance_id:
                record.ai_instance_id = str(ai_instance_id)

            current_node_id = data.get("node_id") or data.get("current_node_id")
            if isinstance(current_node_id, str) and current_node_id.strip():
                record.current_node_id = current_node_id.strip()

            current_step = _safe_int(data.get("step"))
            if current_step is None:
                current_step = _safe_int(data.get("current_step"))
            if current_step is not None:
                record.current_step = current_step

            total_steps = _safe_int(data.get("total_steps"))
            if total_steps is None:
                total_steps = _safe_int(data.get("new_total_steps"))
            if total_steps is not None:
                record.total_steps = total_steps

            self._apply_usage_locked(record, data)

            if event_type in _TERMINAL_EVENT_TYPES:
                record.terminal = True

    async def collect_runtime_snapshot(
        self,
        *,
        db: AsyncSession,
        limit: int = 100,
    ) -> dict[str, Any]:
        reconciled = await execution_liveness_reconciliation.reconcile_stale_executions(db)
        if reconciled:
            await db.commit()

        active_states = await crud_execution_state.get_active_executions(db)
        safe_limit = max(1, min(int(limit), 500))
        # `limit` bounds the DETAIL payload, never the counts. Truncating the working
        # set here made every summary count a truncated count: the Overview card asks
        # for limit=1 (it only wants aggregates) and therefore read "active AI 1 /
        # sessions 1 / executions 1" no matter how many executions were live, and the
        # live-token total covered a single execution. The truncation also kept the
        # OLDEST rows, so the one execution it did report was the least current.
        total_active_execution_count = len(active_states)
        total_active_session_count = len(
            {state.session_id for state in active_states if getattr(state, "session_id", None) is not None}
        )
        total_active_ai_count = len(
            {state.ai_instance_id for state in active_states if getattr(state, "ai_instance_id", None) is not None}
        )
        total_running_count = sum(1 for state in active_states if getattr(state, "status", None) == "running")
        total_pending_count = sum(1 for state in active_states if getattr(state, "status", None) == "pending")

        session_ids = {state.session_id for state in active_states if getattr(state, "session_id", None) is not None}
        user_ids = {state.user_id for state in active_states if getattr(state, "user_id", None) is not None}
        ai_ids = {state.ai_instance_id for state in active_states if getattr(state, "ai_instance_id", None) is not None}

        session_map = await self._load_chat_sessions(db, session_ids)
        user_map = await self._load_users(db, user_ids)
        ai_map = await self._load_ai_instances(db, ai_ids)

        active_execution_ids = {str(state.execution_id) for state in active_states}
        with self._lock:
            self._prune_locked(active_execution_ids=active_execution_ids)
            runtime_map = dict(self._records)

        # Detail is bounded here, keeping the MOST RECENT executions. Bounding the
        # source list instead both truncated the counts and kept the oldest rows.
        detail_states = sorted(
            active_states,
            key=lambda state: (
                _sort_datetime_value(
                    getattr(state, "updated_at", None)
                    or getattr(state, "started_at", None)
                    or getattr(state, "created_at", None)
                ),
                str(getattr(state, "execution_id", "")),
            ),
            reverse=True,
        )[:safe_limit]

        execution_items = [
            self._serialize_execution(
                state=state,
                runtime=runtime_map.get(str(state.execution_id)),
                session_map=session_map,
                user_map=user_map,
                ai_map=ai_map,
            )
            for state in detail_states
        ]

        session_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in execution_items:
            session_groups[str(item["monitor_key"])].append(item)

        session_items = [
            self._serialize_session(group_key=group_key, executions=executions)
            for group_key, executions in session_groups.items()
        ]
        session_items.sort(
            key=lambda item: (
                _sort_datetime_value(
                    item.get("last_event_at")
                    or item.get("updated_at")
                    or item.get("started_at")
                    or item.get("created_at")
                ),
                item.get("monitor_key"),
            ),
            reverse=True,
        )

        ai_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in session_items:
            ai_groups[self._build_ai_group_key(item)].append(item)

        ai_group_items = [
            self._serialize_ai_group(group_key=group_key, sessions=sessions)
            for group_key, sessions in ai_groups.items()
        ]
        ai_group_items.sort(
            key=lambda item: (
                _sort_datetime_value(
                    item.get("last_event_at")
                    or item.get("updated_at")
                    or item.get("started_at")
                    or item.get("created_at")
                ),
                item.get("monitor_key"),
            ),
            reverse=True,
        )

        execution_totals = _sum_token_totals([item.get("token_totals") for item in execution_items])
        budget = self._aggregate_budgets([item.get("budget") for item in execution_items])
        # Counts come from the full active set; token totals and budget are aggregated
        # over the rows actually returned, so `truncated` tells the caller when those
        # two describe a subset rather than everything.
        summary = {
            "active_ai_count": total_active_ai_count,
            "active_execution_count": total_active_execution_count,
            "active_session_count": total_active_session_count,
            "running_count": total_running_count,
            "pending_count": total_pending_count,
            "token_totals": execution_totals,
            "budget": budget,
            "detail_execution_count": len(execution_items),
            "truncated": len(execution_items) < total_active_execution_count,
            # Live counters come from a PROCESS-LOCAL observation dict, populated by
            # run_execution. With the arq backend that runs in the graph-worker process,
            # so the API process serving this request has no record and every live token
            # / budget / last-event field is structurally absent — not zero. Callers must
            # render "—" rather than 0 when this is 0.
            "runtime_observed_executions": sum(
                1 for item in execution_items if item.get("monitoring_source") == "live"
            ),
        }

        return {
            "generated_at": datetime.now(UTC),
            "summary": summary,
            "ai_groups": ai_group_items,
            "sessions": session_items,
        }

    async def cancel_execution(
        self,
        *,
        db: AsyncSession,
        execution_id: UUID,
        reason: str,
    ) -> dict[str, Any]:
        state = await crud_execution_state.get_execution_state(db, execution_id)
        if state is None or str(getattr(state, "status", "")).lower() not in ACTIVE_EXECUTION_STATUSES:
            return self._build_control_response(
                scope="execution",
                reason=reason,
                requested_count=0,
                cancelled_execution_ids=[],
                cancelled_session_ids=[],
            )
        return await self._cancel_states(
            db=db,
            states=[state],
            reason=reason,
            scope="execution",
        )

    async def cancel_session(
        self,
        *,
        db: AsyncSession,
        session_id: UUID,
        reason: str,
    ) -> dict[str, Any]:
        active_states = await crud_execution_state.get_active_executions(db)
        scoped = [state for state in active_states if getattr(state, "session_id", None) == session_id]
        return await self._cancel_states(
            db=db,
            states=scoped,
            reason=reason,
            scope="session",
        )

    async def cancel_all(
        self,
        *,
        db: AsyncSession,
        reason: str,
    ) -> dict[str, Any]:
        active_states = await crud_execution_state.get_active_executions(db)
        return await self._cancel_states(
            db=db,
            states=active_states,
            reason=reason,
            scope="all",
        )

    def _apply_usage_locked(self, record: _RuntimeExecutionRecord, source: dict[str, Any]) -> None:
        usage_candidate = source.get("totals")
        if not isinstance(usage_candidate, dict):
            usage_candidate = source.get("usage")

        token_usage = source.get("token_usage")
        if not isinstance(token_usage, dict):
            token_usage = None
        if token_usage is not None:
            usage_candidate = (
                token_usage.get("totals")
                if isinstance(token_usage.get("totals"), dict)
                else token_usage.get("usage")
            ) or usage_candidate

        normalized_usage = normalize_usage_payload(usage_candidate if isinstance(usage_candidate, dict) else {})
        step = _safe_int(source.get("step"))
        iteration = _safe_int(source.get("iteration"))
        if token_usage is not None and _safe_int(token_usage.get("iteration")) is not None:
            iteration = _safe_int(token_usage.get("iteration"))

        if normalized_usage:
            record_key = f"{step if step is not None else -1}:{iteration if iteration is not None else -1}"
            previous = record.usage_records.get(record_key)
            record.usage_records[record_key] = _RuntimeTokenRecord(
                step=step,
                iteration=iteration,
                totals=_max_token_totals(
                    previous.totals if previous else None,
                    normalized_usage,
                ),
            )
            if iteration is not None:
                record.latest_iteration = iteration

        self._apply_budget_locked(record, source=source, token_usage=token_usage)

    def _apply_budget_locked(
        self,
        record: _RuntimeExecutionRecord,
        *,
        source: dict[str, Any],
        token_usage: dict[str, Any] | None,
    ) -> None:
        grid = source.get("grid") if isinstance(source.get("grid"), dict) else {}
        grid_budget = _safe_int(grid.get("capacity_tokens"))
        if grid_budget is not None and grid_budget > 0:
            record.prompt_budget = grid_budget

        grid_used = _safe_int(grid.get("used_tokens"))
        if grid_used is not None and grid_used >= 0:
            record.prompt_used_tokens = grid_used

        grid_remaining = _safe_int(grid.get("remaining_tokens"))
        if grid_remaining is not None and grid_remaining >= 0:
            record.prompt_remaining_tokens = grid_remaining

        grid_percent = _safe_float(grid.get("usage_percent"))
        if grid_percent is not None and grid_percent >= 0:
            record.prompt_usage_percent = round(grid_percent, 2)

        if token_usage is None:
            return

        prompt = token_usage.get("prompt")
        prompt_snapshot = prompt if isinstance(prompt, dict) else {}
        limits = prompt_snapshot.get("limits") if isinstance(prompt_snapshot.get("limits"), dict) else {}

        prompt_budget = _safe_int(limits.get("prompt_budget"))
        if prompt_budget is None or prompt_budget <= 0:
            prompt_budget = _safe_int(limits.get("input_limit"))
        if prompt_budget is not None and prompt_budget > 0:
            record.prompt_budget = prompt_budget

        prompt_total = _safe_int(prompt_snapshot.get("total_tokens"))
        if prompt_total is not None and prompt_total >= 0:
            record.prompt_used_tokens = prompt_total

        if (
            isinstance(record.prompt_budget, int)
            and record.prompt_budget > 0
            and isinstance(record.prompt_used_tokens, int)
            and record.prompt_used_tokens >= 0
        ):
            record.prompt_remaining_tokens = max(record.prompt_budget - record.prompt_used_tokens, 0)
            record.prompt_usage_percent = round(
                min((record.prompt_used_tokens / record.prompt_budget) * 100.0, 100.0),
                2,
            )

    async def _cancel_states(
        self,
        *,
        db: AsyncSession,
        states: list[Any],
        reason: str,
        scope: str,
    ) -> dict[str, Any]:
        requested_states = [
            state
            for state in states
            if str(getattr(state, "status", "")).lower() in ACTIVE_EXECUTION_STATUSES
        ]
        cancelled_execution_ids: list[str] = []
        cancelled_session_ids: set[str] = set()
        affected_sessions: set[tuple[str, str, str | None]] = set()

        for state in requested_states:
            execution_id = getattr(state, "execution_id", None)
            user_id = getattr(state, "user_id", None)
            if execution_id is None or user_id is None:
                continue
            cancelled = await crud_execution_state.cancel_execution(
                db=db,
                execution_id=execution_id,
                user_id=user_id,
                reason=reason,
                reason_category="cancel",
                message=reason,
            )
            if not cancelled:
                continue
            cancelled_execution_ids.append(str(execution_id))
            session_id = getattr(state, "session_id", None)
            ai_instance_id = getattr(state, "ai_instance_id", None)
            if session_id is not None:
                cancelled_session_ids.add(str(session_id))
                affected_sessions.add((str(user_id), str(session_id), str(ai_instance_id) if ai_instance_id else None))

        if cancelled_execution_ids:
            await db.commit()
            await notify_execution_cancellations(
                execution_ids=cancelled_execution_ids,
                reason=reason,
                logger=logger,
                event_bus_factory=get_event_bus,
                inprocess_task_getter=get_inprocess_task,
            )
            for user_id, session_id, ai_instance_id in affected_sessions:
                await publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=user_id,
                    session_id=session_id,
                    source="dashboard_runtime_monitor",
                    owner_profile_id=ai_instance_id,
                )

        with self._lock:
            for execution_id in cancelled_execution_ids:
                self._records.pop(execution_id, None)

        return self._build_control_response(
            scope=scope,
            reason=reason,
            requested_count=len(requested_states),
            cancelled_execution_ids=cancelled_execution_ids,
            cancelled_session_ids=sorted(cancelled_session_ids),
        )

    def _serialize_execution(
        self,
        *,
        state: Any,
        runtime: _RuntimeExecutionRecord | None,
        session_map: dict[UUID, ChatSession],
        user_map: dict[UUID, User],
        ai_map: dict[UUID, AIInstance],
    ) -> dict[str, Any]:
        execution_id = getattr(state, "execution_id")
        session_id = getattr(state, "session_id", None)
        user_id = getattr(state, "user_id", None)
        ai_instance_id = getattr(state, "ai_instance_id", None)
        input_data = getattr(state, "input_data", None) if isinstance(getattr(state, "input_data", None), dict) else {}

        session = session_map.get(session_id) if session_id is not None else None
        user = user_map.get(user_id) if user_id is not None else None
        ai_instance = ai_map.get(ai_instance_id) if ai_instance_id is not None else None

        runtime_totals = runtime.token_totals() if runtime else _zero_token_totals()
        request_preview = (
            (runtime.request_preview if runtime else None)
            or _preview_user_message(input_data.get("user_message"))
            or None
        )
        current_step = runtime.current_step if runtime and runtime.current_step is not None else getattr(state, "current_step", None)
        total_steps = runtime.total_steps if runtime and runtime.total_steps is not None else getattr(state, "total_steps", None)
        current_node_id = (
            runtime.current_node_id if runtime and runtime.current_node_id is not None else getattr(state, "current_node_id", None)
        )
        last_event_at = runtime.last_event_at if runtime else None

        monitor_key = str(session_id) if session_id is not None else f"execution:{execution_id}"
        return {
            "monitor_key": monitor_key,
            "execution_id": execution_id,
            "session_id": session_id,
            "session_name": getattr(session, "name", None) or request_preview,
            "user_id": user_id,
            "user_label": _user_label(user, user_id),
            "user_email": getattr(user, "email", None),
            "ai_instance_id": ai_instance_id,
            "ai_name": getattr(ai_instance, "name", None) or (str(ai_instance_id) if ai_instance_id else "unknown"),
            "status": str(getattr(state, "status", "")).strip().lower(),
            "current_node_id": current_node_id,
            "current_step": current_step,
            "total_steps": total_steps,
            "created_at": getattr(state, "created_at", None),
            "started_at": getattr(state, "started_at", None),
            "updated_at": getattr(state, "updated_at", None),
            "last_event_type": runtime.last_event_type if runtime else None,
            "last_event_at": last_event_at,
            "interrupt_mode": (
                runtime.interrupt_mode
                if runtime and runtime.interrupt_mode
                else input_data.get("interrupt_mode")
            ),
            "request_preview": request_preview,
            "monitoring_source": "live" if runtime and last_event_at is not None else "db",
            "latest_iteration": runtime.latest_iteration if runtime else None,
            "token_totals": runtime_totals,
            "budget": _build_budget_snapshot(
                prompt_budget=runtime.prompt_budget if runtime else None,
                used_tokens=runtime.prompt_used_tokens if runtime else None,
                remaining_tokens=runtime.prompt_remaining_tokens if runtime else None,
                usage_percent=runtime.prompt_usage_percent if runtime else None,
            ),
        }

    def _serialize_session(self, *, group_key: str, executions: list[dict[str, Any]]) -> dict[str, Any]:
        sorted_executions = sorted(
            executions,
            key=lambda item: (
                _sort_datetime_value(
                    item.get("last_event_at")
                    or item.get("updated_at")
                    or item.get("started_at")
                    or item.get("created_at")
                ),
                item.get("execution_id"),
            ),
            reverse=True,
        )
        head = sorted_executions[0]
        token_totals = _sum_token_totals([item.get("token_totals") for item in sorted_executions])
        budget = self._aggregate_budgets([item.get("budget") for item in sorted_executions])
        session_id = head.get("session_id")

        return {
            "monitor_key": group_key,
            "session_id": session_id,
            "session_name": head.get("session_name"),
            "user_id": head.get("user_id"),
            "user_label": head.get("user_label"),
            "user_email": head.get("user_email"),
            "ai_instance_id": head.get("ai_instance_id"),
            "ai_name": head.get("ai_name"),
            "statuses": _normalize_status_list([str(item.get("status") or "") for item in sorted_executions]),
            "active_execution_count": len(sorted_executions),
            "execution_ids": [item.get("execution_id") for item in sorted_executions],
            "created_at": min((item.get("created_at") for item in sorted_executions if item.get("created_at")), default=None),
            "started_at": min((item.get("started_at") for item in sorted_executions if item.get("started_at")), default=None),
            "updated_at": max((item.get("updated_at") for item in sorted_executions if item.get("updated_at")), default=None),
            "last_event_type": head.get("last_event_type"),
            "last_event_at": max((item.get("last_event_at") for item in sorted_executions if item.get("last_event_at")), default=None),
            "request_preview": head.get("request_preview"),
            "token_totals": token_totals,
            "budget": budget,
            "can_cancel_session": session_id is not None,
            "executions": sorted_executions,
        }

    def _build_ai_group_key(self, session_item: dict[str, Any]) -> str:
        ai_instance_id = session_item.get("ai_instance_id")
        if ai_instance_id is not None:
            return str(ai_instance_id)

        ai_name = str(session_item.get("ai_name") or "").strip().lower()
        if ai_name:
            return f"ai-name:{ai_name}"
        return "ai-name:unknown"

    def _serialize_ai_group(self, *, group_key: str, sessions: list[dict[str, Any]]) -> dict[str, Any]:
        sorted_sessions = sorted(
            sessions,
            key=lambda item: _sort_datetime_value(
                item.get("last_event_at")
                or item.get("updated_at")
                or item.get("started_at")
                or item.get("created_at")
            ),
            reverse=True,
        )
        head = sorted_sessions[0]
        token_totals = _sum_token_totals([item.get("token_totals") for item in sorted_sessions])
        budget = self._aggregate_budgets([item.get("budget") for item in sorted_sessions])
        status_items = [
            str(status)
            for item in sorted_sessions
            for status in (item.get("statuses") if isinstance(item.get("statuses"), list) else [])
        ]

        return {
            "monitor_key": group_key,
            "ai_instance_id": head.get("ai_instance_id"),
            "ai_name": head.get("ai_name") or "unknown",
            "statuses": _normalize_status_list(status_items),
            "active_session_count": len(sorted_sessions),
            "active_execution_count": sum(int(item.get("active_execution_count") or 0) for item in sorted_sessions),
            "session_ids": [
                item.get("session_id")
                for item in sorted_sessions
                if item.get("session_id") is not None
            ],
            "created_at": min((item.get("created_at") for item in sorted_sessions if item.get("created_at")), default=None),
            "started_at": min((item.get("started_at") for item in sorted_sessions if item.get("started_at")), default=None),
            "updated_at": max((item.get("updated_at") for item in sorted_sessions if item.get("updated_at")), default=None),
            "last_event_type": head.get("last_event_type"),
            "last_event_at": max((item.get("last_event_at") for item in sorted_sessions if item.get("last_event_at")), default=None),
            "token_totals": token_totals,
            "budget": budget,
            "sessions": sorted_sessions,
        }

    def _aggregate_budgets(self, budgets: list[dict[str, Any] | None]) -> dict[str, Any]:
        prompt_budget = 0
        used_tokens = 0
        remaining_tokens = 0
        has_budget = False
        for budget in budgets:
            if not isinstance(budget, dict):
                continue
            next_prompt_budget = _safe_int(budget.get("prompt_budget"))
            next_used = _safe_int(budget.get("used_tokens"))
            next_remaining = _safe_int(budget.get("remaining_tokens"))
            if next_prompt_budget is not None and next_prompt_budget > 0:
                has_budget = True
                prompt_budget += next_prompt_budget
            if next_used is not None and next_used >= 0:
                used_tokens += next_used
            if next_remaining is not None and next_remaining >= 0:
                remaining_tokens += next_remaining

        usage_percent = None
        if has_budget and prompt_budget > 0:
            usage_percent = round(min((used_tokens / prompt_budget) * 100.0, 100.0), 2)

        return _build_budget_snapshot(
            prompt_budget=prompt_budget if has_budget else None,
            used_tokens=used_tokens if has_budget else None,
            remaining_tokens=remaining_tokens if has_budget else None,
            usage_percent=usage_percent,
        )

    def _build_control_response(
        self,
        *,
        scope: str,
        reason: str,
        requested_count: int,
        cancelled_execution_ids: list[str],
        cancelled_session_ids: list[str],
    ) -> dict[str, Any]:
        return {
            "scope": scope,
            "reason": reason,
            "requested_count": int(requested_count),
            "cancelled_count": len(cancelled_execution_ids),
            "cancelled_execution_ids": cancelled_execution_ids,
            "cancelled_session_ids": cancelled_session_ids,
            "generated_at": datetime.now(UTC),
        }

    async def _load_chat_sessions(self, db: AsyncSession, session_ids: set[UUID]) -> dict[UUID, ChatSession]:
        if not session_ids:
            return {}
        result = await db.execute(select(ChatSession).where(ChatSession.session_id.in_(tuple(session_ids))))
        rows = list(result.scalars().all())
        return {row.session_id: row for row in rows}

    async def _load_users(self, db: AsyncSession, user_ids: set[UUID]) -> dict[UUID, User]:
        if not user_ids:
            return {}
        result = await db.execute(select(User).where(User.user_id.in_(tuple(user_ids))))
        rows = list(result.scalars().all())
        return {row.user_id: row for row in rows}

    async def _load_ai_instances(self, db: AsyncSession, ai_ids: set[UUID]) -> dict[UUID, AIInstance]:
        if not ai_ids:
            return {}
        result = await db.execute(select(AIInstance).where(AIInstance.ai_instance_id.in_(tuple(ai_ids))))
        rows = list(result.scalars().all())
        return {row.ai_instance_id: row for row in rows}

    def _prune_locked(self, *, active_execution_ids: set[str] | None) -> None:
        now = datetime.now(UTC)
        stale_ids: list[str] = []
        for execution_id, record in self._records.items():
            if active_execution_ids is not None and execution_id not in active_execution_ids:
                if record.last_event_at is None or now - record.last_event_at >= _RUNTIME_RECORD_TTL:
                    stale_ids.append(execution_id)
                    continue
                if record.terminal:
                    stale_ids.append(execution_id)
                    continue
            if active_execution_ids is None and record.last_event_at is not None and now - record.last_event_at >= _RUNTIME_RECORD_TTL:
                stale_ids.append(execution_id)

        for execution_id in stale_ids:
            self._records.pop(execution_id, None)


_dashboard_runtime_monitor_service: DashboardRuntimeMonitorService | None = None


def get_dashboard_runtime_monitor_service() -> DashboardRuntimeMonitorService:
    global _dashboard_runtime_monitor_service
    if _dashboard_runtime_monitor_service is None:
        _dashboard_runtime_monitor_service = DashboardRuntimeMonitorService()
    return _dashboard_runtime_monitor_service
