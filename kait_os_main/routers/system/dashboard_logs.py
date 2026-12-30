"""Developer dashboard backend log APIs."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.schemas.dashboard_logs import (
    DashboardLogCoverageResponse,
    DashboardLogEntriesResponse,
    DashboardLogEntryResponse,
)
from kait_os_main.services.system.authn import (
    get_current_active_user,
    get_current_active_user_sse,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    DashboardLogEntry,
    DashboardLogQuery,
    build_log_correlation_ref,
    classify_log_correlation_relation,
    classify_log_correlation_scope,
    parse_log_levels,
)
from kait_os_main.services.system.dashboard_logs_service import get_dashboard_log_stream_service

router = APIRouter(prefix="/system/logs")


def _normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _build_query(
    *,
    level: str | None,
    service: str | None,
    since: datetime | None,
    until: datetime | None,
    execution_id: str | None,
    session_id: str | None,
    ai_instance_id: str | None,
    user_id: str | None,
    turn_id: str | None,
    provider: str | None,
    model: str | None,
    openai_response_id: str | None,
    response_status: str | None,
) -> DashboardLogQuery:
    return DashboardLogQuery(
        levels=parse_log_levels(level),
        service=service,
        since=_normalize_datetime(since),
        until=_normalize_datetime(until),
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        provider=provider,
        model=model,
        openai_response_id=openai_response_id,
        response_status=response_status,
    )


def _serialize_entry(
    entry: DashboardLogEntry,
    *,
    correlation_target: DashboardLogQuery | None = None,
) -> DashboardLogEntryResponse:
    target = correlation_target or DashboardLogQuery()
    return DashboardLogEntryResponse(
        entry_id=entry.entry_id,
        cursor=int(getattr(entry, "cursor", 0) or 0),
        process_id=int(getattr(entry, "process_id", 0) or 0),
        created_at=entry.created_at,
        created_at_ms=entry.created_at_ms,
        level=entry.level,
        logger=entry.logger,
        service=entry.service,
        message=entry.message,
        request_id=entry.request_id,
        response_id=entry.response_id,
        execution_id=entry.execution_id,
        session_id=entry.session_id,
        ai_instance_id=entry.ai_instance_id,
        user_id=entry.user_id,
        turn_id=entry.turn_id,
        provider=entry.provider,
        model=entry.model,
        openai_response_id=entry.openai_response_id,
        response_status=entry.response_status,
        correlation_ref=build_log_correlation_ref(entry),
        correlation_scope=classify_log_correlation_scope(entry),
        correlation_relation=classify_log_correlation_relation(entry, target),
    )


def _format_sse(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_coverage(raw_coverage: dict[str, Any] | None) -> DashboardLogCoverageResponse:
    """Normalize service read coverage into the response contract.

    Tolerates a log service without coverage support: the native handler layer can
    hot-reload this service module, and the router must keep serving logs rather
    than 500 when it meets an older shape. The default is the conservative claim
    (single process), never an unearned "covers everything".
    """

    if not isinstance(raw_coverage, dict) or not raw_coverage:
        return DashboardLogCoverageResponse(current_process_id=os.getpid())
    known_fields = set(DashboardLogCoverageResponse.model_fields)
    return DashboardLogCoverageResponse(
        **{key: value for key, value in raw_coverage.items() if key in known_fields}
    )


@router.get("/entries", response_model=DashboardLogEntriesResponse)
async def list_dashboard_logs(
    level: str | None = Query(default=None, description="Comma-separated levels (e.g. INFO,ERROR)"),
    service: str | None = Query(default=None, description="Logger/service filter"),
    since: datetime | None = Query(default=None, description="Lower bound timestamp (ISO8601)"),
    until: datetime | None = Query(default=None, description="Upper bound timestamp (ISO8601)"),
    execution_id: str | None = Query(default=None, description="Exact execution_id filter"),
    session_id: str | None = Query(default=None, description="Exact session_id filter"),
    ai_instance_id: str | None = Query(default=None, description="Exact ai_instance_id filter"),
    user_id: str | None = Query(default=None, description="Exact user_id filter"),
    turn_id: str | None = Query(default=None, description="Exact turn_id filter"),
    provider: str | None = Query(default=None, description="Exact provider filter"),
    model: str | None = Query(default=None, description="Exact model filter"),
    openai_response_id: str | None = Query(default=None, description="Exact openai_response_id filter"),
    response_status: str | None = Query(default=None, description="Exact response_status filter"),
    before_id: int | None = Query(default=None, ge=1, description="Cursor for pagination"),
    limit: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(get_current_active_user),
) -> DashboardLogEntriesResponse:
    await require_admin(current_user)
    query = _build_query(
        level=level,
        service=service,
        since=since,
        until=until,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        provider=provider,
        model=model,
        openai_response_id=openai_response_id,
        response_status=response_status,
    )
    log_service = get_dashboard_log_stream_service()
    # Read the cross-process shared sink whenever it is available. Reading only the
    # process-local buffer made this endpoint structurally blind to every process
    # except the API server -- notably the arq graph-worker process that runs
    # executions, whose log records were unreachable in normal operation.
    list_with_diagnostics = getattr(log_service, "list_entries_with_diagnostics", None)
    if callable(list_with_diagnostics):
        entries, has_more, read_coverage = list_with_diagnostics(
            query=query,
            limit=limit,
            before_id=before_id,
        )
    else:
        entries, has_more = log_service.list_entries(
            query=query,
            limit=limit,
            before_id=before_id,
        )
        read_coverage = None

    serialized_entries = [_serialize_entry(entry, correlation_target=query) for entry in entries]
    # The cursor, not entry_id: entry_id is only unique inside the store that
    # served the page, so an entry_id cursor pages incorrectly if the next request
    # is answered by the other store.
    next_before_id = int(getattr(entries[-1], "cursor", 0) or 0) if has_more and entries else None
    return DashboardLogEntriesResponse(
        entries=serialized_entries,
        has_more=has_more,
        next_before_id=next_before_id or None,
        coverage=_build_coverage(read_coverage),
    )


@router.get("/stream")
async def stream_dashboard_logs(
    request: Request,
    level: str | None = Query(default=None, description="Comma-separated levels (e.g. INFO,ERROR)"),
    service: str | None = Query(default=None, description="Logger/service filter"),
    since: datetime | None = Query(default=None, description="Lower bound timestamp (ISO8601)"),
    until: datetime | None = Query(default=None, description="Upper bound timestamp (ISO8601)"),
    execution_id: str | None = Query(default=None, description="Exact execution_id filter"),
    session_id: str | None = Query(default=None, description="Exact session_id filter"),
    ai_instance_id: str | None = Query(default=None, description="Exact ai_instance_id filter"),
    user_id: str | None = Query(default=None, description="Exact user_id filter"),
    turn_id: str | None = Query(default=None, description="Exact turn_id filter"),
    provider: str | None = Query(default=None, description="Exact provider filter"),
    model: str | None = Query(default=None, description="Exact model filter"),
    openai_response_id: str | None = Query(default=None, description="Exact openai_response_id filter"),
    response_status: str | None = Query(default=None, description="Exact response_status filter"),
    after_id: int | None = Query(default=None, ge=0, description="Incremental cursor"),
    batch: int = Query(default=120, ge=1, le=200, description="Max entries per poll"),
    current_user: User = Depends(get_current_active_user_sse),
) -> StreamingResponse:
    await require_admin(current_user)
    query = _build_query(
        level=level,
        service=service,
        since=since,
        until=until,
        execution_id=execution_id,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        provider=provider,
        model=model,
        openai_response_id=openai_response_id,
        response_status=response_status,
    )
    log_service = get_dashboard_log_stream_service()
    # Same coverage requirement as /entries: tail the shared sink when available so
    # the live view is not restricted to this process. Cursors are unified, so the
    # tail cursor stays valid even if a poll is answered by the other store.
    list_after_with_diagnostics = getattr(log_service, "list_entries_after_with_diagnostics", None)
    latest_cursor_with_diagnostics = getattr(log_service, "get_latest_cursor_with_diagnostics", None)

    initial_coverage: dict[str, Any] | None = None
    if after_id is not None:
        initial_cursor = after_id
    elif callable(latest_cursor_with_diagnostics):
        initial_cursor, initial_coverage = latest_cursor_with_diagnostics()
    else:
        initial_cursor = log_service.get_latest_entry_id()

    async def event_generator() -> AsyncGenerator[str, None]:
        cursor = initial_cursor
        poll_interval = 0.75
        coverage = initial_coverage

        try:
            yield _format_sse(
                "connected",
                {"cursor": cursor, "coverage": _build_coverage(coverage).model_dump()},
            )

            while True:
                if await request.is_disconnected():
                    break

                if callable(list_after_with_diagnostics):
                    entries, coverage = list_after_with_diagnostics(
                        query=query,
                        after_id=cursor,
                        limit=batch,
                    )
                else:
                    entries = log_service.list_entries_after(
                        query=query,
                        after_id=cursor,
                        limit=batch,
                    )
                if entries:
                    for entry in entries:
                        cursor = max(cursor, int(getattr(entry, "cursor", 0) or 0))
                        payload = _serialize_entry(entry, correlation_target=query).model_dump()
                        yield _format_sse("log", payload)

                await asyncio.sleep(poll_interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            yield _format_sse("error", {"message": "Dashboard log stream interrupted."})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
