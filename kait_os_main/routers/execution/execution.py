"""
Execution Router - 비동기 그래프 실행 API

이 라우터는 arq 작업 큐 기반의 비동기 그래프 실행을 제공합니다.
기존 /conversation/stream의 동기 방식을 대체합니다.

Architecture:
    POST /execute  → execution_id 즉시 반환, 백그라운드에서 실행
    GET  /events   → SSE로 실행 이벤트 스트리밍
    GET  /status   → 현재 실행 상태 조회
    DELETE /cancel → 실행 취소

Usage Flow:
    1. Client: POST /execute → { execution_id, events_url }
    2. Client: EventSource(events_url) → 실시간 이벤트 수신
    3. Client: 연결 끊어도 백그라운드 실행 계속
    4. Client: GET /status → 나중에 결과 조회 가능
"""

import logging
import os
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.db_models.user import User
from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.schemas.execution import (
    CancelExecutionResponse,
    ExecutionInputInjectionRequest,
    ExecutionInputInjectionResponse,
    ExecutionListItem,
    ExecutionListResponse,
    ExecutionReentryJournalDelta,
    ExecutionReentryJournalPageResponse,
    ExecutionResultResponse,
    ExecutionStartRequest,
    ExecutionStartResponse,
    ExecutionStatusResponse,
)
from kait_os_main.services.events.event_bus import get_event_bus
from kait_os_main.services.events.event_types import is_terminal_event
from kait_os_main.services.execution import execution_liveness_reconciliation
from kait_os_main.services.execution import execution_websocket_io
from kait_os_main.services.execution import execution_websocket_transport
from kait_os_main.services.execution import live_turn_reentry_transport
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.owner_input_attestation import (
    build_jwt_execution_owner_input_admission,
)
from kait_os_main.services.conversation.public_ingress import (
    sanitize_public_request_metadata,
)

from kait_os_main.services.execution.restart_admission import RestartAdmissionBlockedError
from kait_os_main.services.execution.pending_input_runtime_state import (
    extract_execution_pending_input_injections,
    extract_execution_pending_input_injection_revision,
)
from kait_os_main.services.execution.hitl_runtime_state import (
    build_execution_hitl_residue,
    build_execution_live_hitl_actionability,
)
from kait_os_main.services.execution.live_turn_reentry_read_model import (
    DEFAULT_LIVE_TURN_REENTRY_PAGE_SIZE,
    MAX_LIVE_TURN_REENTRY_PAGE_SIZE,
    get_live_turn_reentry_journal_tail_seq,
    list_live_turn_reentry_journal_page,
)
from kait_os_main.services.execution.actor_input_transition_barrier import (
    PERSONAL_OWNER_STEERING_SOURCE,
    PERSONAL_STEERING_NOT_APPLIED_TERMINAL,
)
from kait_os_main.services.execution.runtime_wake_dispatch import (
    LIVE_INPUT_ATTACHMENTS_UNSUPPORTED_REASON,
    dispatch_existing_execution_input_wake,
    read_closed_owner_steering_attempt,
)
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableTransitionConflict,
    DurableTransitionVerificationRequired,
)
from kait_os_main.services.execution.pipeline_interrupted_contract import (
    is_terminal_execution_status,
)
from kait_os_main.services.execution.run_cache_store import resolve_run_cache_for_response
from kait_os_main.services.execution.session_runnable_slot import (
    SessionRunnableAdmissionBlockedError,
    assert_session_runnable_rollout_available,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    publish_session_runtime_state_event_snapshot,
)
from kait_os_main.services.execution.terminal_event_factory import build_failure_terminal_events
from kait_os_main.services.system.rate_limiter import get_rate_limiter
from kait_os_main.services.system.redis_pool import RedisUnavailableError
from kait_os_main.services.system.authn import get_current_active_user, get_current_active_user_short
from kait_os_main.services.system.authn import require_websocket_auth
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger(__name__)
router = APIRouter()

_BOOTSTRAP_PREPARING_PROCESSOR_NAME = "Preparing execution"
_BOOTSTRAP_PREPARING_NODE_ID = "__bootstrap_preparing_execution__"

# SSE liveness: sse-starlette emits `: ping` comment frames on this cadence.
# Studio's silence watchdog (VITE_KAIT_STREAM_SILENCE_TIMEOUT_MS, 20s default)
# treats those comments as transport liveness, so a long-running tool no longer
# forces a reconnect. Keep this well under the client window.
_EXECUTION_SSE_PING_INTERVAL_SECONDS = 10.0


def _coerce_positive_float_env(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        parsed = float(str(raw_value).replace(",", "").replace("_", "").strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _resolve_execution_sse_ping_interval_seconds() -> float:
    return _coerce_positive_float_env(
        "KAIT_EXECUTION_SSE_PING_INTERVAL_SECONDS",
        _EXECUTION_SSE_PING_INTERVAL_SECONDS,
    )


def _coerce_execution_route_user_id(current_user: User | Any) -> str:
    return str(getattr(current_user, "user_id", "") or "unknown")


def _log_execution_route_exception(
    *,
    trace_phase: str,
    route_template: str,
    execution_id: UUID,
    current_user: User | Any,
    stage: str,
    exc: Exception,
    recoverable: bool,
    context_fields: dict[str, Any] | None = None,
) -> None:
    """Emit structured diagnostics for execution route failures without owning recovery semantics."""

    user_id = _coerce_execution_route_user_id(current_user)
    safe_context = dict(context_fields or {})
    logger.exception(
        "[ExecutionRoute] %s failed: execution_id=%s user_id=%s stage=%s recoverable=%s error_type=%s error=%s context=%s",
        route_template,
        execution_id,
        user_id,
        stage,
        recoverable,
        type(exc).__name__,
        exc,
        safe_context,
    )
    emit_execution_trace(
        trace_phase,
        status="warning" if recoverable else "error",
        route_template=route_template,
        execution_id=str(execution_id),
        user_id=user_id,
        failure_stage=stage,
        recoverable=bool(recoverable),
        error_type=type(exc).__name__,
        error_message=str(exc),
        **safe_context,
    )


async def _get_reconciled_execution_state_for_user(
    db: AsyncSession,
    execution_id: UUID,
    user_id: UUID,
):
    state, reconciled = await execution_liveness_reconciliation.reconcile_execution_liveness(
        db,
        execution_id,
        user_id=user_id,
    )
    if reconciled:
        await db.commit()
    return state


def _build_terminal_events(
    *,
    execution_id: UUID,
    status: str,
    final_output: Any | None,
    error_info: dict[str, Any] | None,
    error_traceback: str | None,
    interrupt_mode: str = "cancel",
) -> list[dict[str, Any]]:
    if status == ExecutionStatus.COMPLETED:
        return [
            {
                "event": EventType.EXECUTION_COMPLETE.value,
                "data": {
                    "execution_id": str(execution_id),
                    "status": status,
                    "final_output": final_output,
                    "error_info": error_info,
                    "error_traceback": error_traceback,
                },
            }
        ]

    return build_failure_terminal_events(
        execution_id=str(execution_id),
        status=status,
        final_output=final_output,
        error_info=error_info,
        error_traceback=error_traceback,
        interrupt_mode=interrupt_mode,
        metadata_source="execution_router_terminal",
    )


def _build_bootstrap_preparing_processor_start_event(
    *,
    execution_id: UUID,
    state_snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    status = str(state_snapshot.get("status") or "").strip().lower()
    current_node_id = state_snapshot.get("current_node_id")
    if status != str(ExecutionStatus.RUNNING).lower() or current_node_id:
        return None

    data: dict[str, Any] = {
        "execution_id": str(execution_id),
        "processor_name": _BOOTSTRAP_PREPARING_PROCESSOR_NAME,
        "processor_type": "system",
        "node_id": _BOOTSTRAP_PREPARING_NODE_ID,
        "step": 0,
        "bootstrap": True,
        "source": "execution_events_router_snapshot",
    }
    session_id = state_snapshot.get("session_id")
    ai_instance_id = state_snapshot.get("ai_instance_id")
    if session_id:
        data["session_id"] = str(session_id)
    if ai_instance_id:
        data["ai_instance_id"] = str(ai_instance_id)
    return {
        "event": EventType.PROCESSOR_START.value,
        "data": data,
    }


@router.post("/execute", response_model=ExecutionStartResponse)
async def start_execution(
    request: ExecutionStartRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    그래프 실행 시작

    즉시 execution_id를 반환하고, 실제 실행은 백그라운드 워커에서 처리합니다.
    클라이언트는 events_url로 SSE를 구독하여 실시간 이벤트를 받을 수 있습니다.

    Returns:
        ExecutionStartResponse: execution_id, events_url, status_url
    """
    # Rate limiting
    rate_limiter = get_rate_limiter()
    allowed, wait_time = await rate_limiter.check_rate_limit(
        str(current_user.user_id),
        cost=2,  # 실행은 더 높은 비용
    )

    if not allowed:
        raise HTTPException(status_code=429, detail=f"Rate limit exceeded. Please wait {wait_time:.1f} seconds.")

    # AI 인스턴스 검증
    from kait_os_main.crud.ai import crud_cognitive_architecture

    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, request.ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=404, detail=f"AI instance not found: {request.ai_instance_id}")

    # 소유권 확인
    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="You don't have permission to use this AI instance")

    # Optional at the API boundary, but personal runner admission requires a
    # durable session scope before claiming its execution lease and slot epoch.
    # Reuse the session ownership/upsert path below; never relax re-entry checks.
    if request.session_id is None:
        request = request.model_copy(update={"session_id": uuid4()})

    # 실행 ID 생성
    execution_id = uuid4()
    authenticated_owner_input_admission = build_jwt_execution_owner_input_admission(
        execution_id=execution_id,
        user_id=current_user.user_id,
        ai_instance_id=request.ai_instance_id,
        session_id=request.session_id,
    )

    # 입력 데이터 준비
    interrupt_mode = request.interrupt_mode if request.interrupt_mode in ("save", "cancel") else "cancel"
    input_data = {
        "ai_instance_id": str(request.ai_instance_id),
        "session_id": str(request.session_id) if request.session_id else None,
        "user_message": request.user_message,
        "input_type": request.input_type,
        "attachments": request.attachments,
        "metadata": sanitize_public_request_metadata(request.metadata) or None,
        "interrupt_mode": interrupt_mode,
    }

    # 세션 ID가 주어진 경우, 존재/소유권 확인 및 선생성 (FK 보호)
    if request.session_id:
        from kait_os_main.crud.chat import crud_chat_session

        session_meta = await crud_chat_session.get_session(db, request.session_id)
        if session_meta:
            if session_meta.user_id != current_user.user_id:
                raise HTTPException(status_code=403, detail="Session does not belong to current user")
            if session_meta.ai_instance_id != ai_instance.ai_instance_id:
                raise HTTPException(status_code=400, detail="Session does not belong to this AI instance")
        else:
            # 세션이 없으면 먼저 생성해서 execution_state FK 오류를 방지
            default_name = None
            try:
                from kait_os_main.core.sessions import PersonalSession

                default_name = PersonalSession.make_default_session_name(request.user_message)
            except Exception:
                default_name = None

            await crud_chat_session.upsert_session(
                db=db,
                session_id=request.session_id,
                user_id=current_user.user_id,
                ai_instance_id=ai_instance.ai_instance_id,
                name=default_name,
            )

    # 실행 상태 생성
    try:
        if request.session_id:
            await assert_session_runnable_rollout_available(
                db,
                user_id=current_user.user_id,
                session_id=request.session_id,
                ai_instance_id=request.ai_instance_id,
            )
        await crud_execution_state.create_execution_state(
            db=db,
            execution_id=execution_id,
            session_id=request.session_id,
            ai_instance_id=request.ai_instance_id,
            user_id=current_user.user_id,
            input_data=input_data,
            authenticated_owner_input_admission=authenticated_owner_input_admission,
        )
        await db.commit()
    except SessionRunnableAdmissionBlockedError as e:
        logger.warning(
            "[Execution] Session runnable rollout unavailable before state creation: %s",
            e.detail,
        )
        await db.rollback()
        raise HTTPException(
            status_code=503,
            detail="Session execution is temporarily unavailable. Please retry shortly.",
        ) from e
    except RestartAdmissionBlockedError as e:
        logger.warning(f"[Execution] State creation blocked by managed restart fence: {e}")
        await db.rollback()
        raise HTTPException(
            status_code=503,
            detail="System restart is in progress. Please retry shortly.",
        )
    if request.session_id:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=current_user.user_id,
            session_id=request.session_id,
            source="execution_router_enqueue",
            execution_id=execution_id,
            owner_profile_id=request.ai_instance_id,
        )

    # arq 작업 큐에 등록
    try:
        await enqueue_graph_execution(str(execution_id))
        logger.info(f"[Execution] Enqueued execution: {execution_id}")

    except RestartAdmissionBlockedError as e:
        logger.warning(f"[Execution] Admission blocked by managed restart fence: {e}")
        await crud_execution_state.update_execution_status(
            db=db,
            execution_id=execution_id,
            status=ExecutionStatus.INTERRUPTED,
            error_info={
                "reason": "restart_admission_fenced",
                "message": "Execution admission was blocked by a managed restart fence.",
                "detail": e.detail,
            },
        )
        await db.commit()
        if request.session_id:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=current_user.user_id,
                session_id=request.session_id,
                source="execution_router_restart_admission_blocked",
                execution_id=execution_id,
                owner_profile_id=request.ai_instance_id,
            )
        raise HTTPException(status_code=503, detail="System restart is in progress. Please retry shortly.")

    except RedisUnavailableError as e:
        # Redis/Worker가 다운된 경우 - 503 Service Unavailable
        logger.warning(f"[Execution] Redis unavailable: {e}")
        await crud_execution_state.update_execution_status(
            db=db,
            execution_id=execution_id,
            status=ExecutionStatus.FAILED,
            error_info={"message": "Worker service unavailable", "detail": str(e)},
        )
        await db.commit()
        if request.session_id:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=current_user.user_id,
                session_id=request.session_id,
                source="execution_router_enqueue_failed",
                execution_id=execution_id,
                owner_profile_id=request.ai_instance_id,
            )
        raise HTTPException(
            status_code=503, detail="Worker service unavailable. Docker worker가 실행 중인지 확인하세요."
        )

    except Exception as e:
        logger.error(f"[Execution] Failed to enqueue job: {e}")
        # 작업 등록 실패 시 상태 업데이트
        await crud_execution_state.update_execution_status(
            db=db,
            execution_id=execution_id,
            status=ExecutionStatus.FAILED,
            error_info={"message": f"Failed to enqueue job: {str(e)}"},
        )
        await db.commit()
        if request.session_id:
            await publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=current_user.user_id,
                session_id=request.session_id,
                source="execution_router_enqueue_failed",
                execution_id=execution_id,
                owner_profile_id=request.ai_instance_id,
            )
        raise HTTPException(status_code=500, detail="Failed to start execution. Please try again.")

    return ExecutionStartResponse(
        execution_id=execution_id,
        status=ExecutionStatus.PENDING,
        events_url=f"/api/execution/events/{execution_id}",
        status_url=f"/api/execution/status/{execution_id}",
    )


@router.get("/events/{execution_id}")
async def subscribe_events(
    execution_id: UUID,
    current_user: User = Depends(get_current_active_user_short),
):
    """
    실행 이벤트 구독 (SSE)

    Redis Pub/Sub 채널을 구독하여 실시간 이벤트를 SSE로 스트리밍합니다.
    실행이 완료되거나 에러가 발생하면 스트림이 종료됩니다.

    Returns:
        EventSourceResponse: SSE 이벤트 스트림
    """
    from kait_os_main.db_models.database import AsyncSessionLocal

    # ✅ 스트리밍 전에 필요한 데이터는 짧은 세션으로 조회 후 즉시 닫기
    try:
        async with AsyncSessionLocal() as db:
            state = await _get_reconciled_execution_state_for_user(db, execution_id, current_user.user_id)

            if not state:
                raise HTTPException(status_code=404, detail=f"Execution not found: {execution_id}")

            # ORM 객체는 세션 종료 후 detach되므로 필요한 값만 복사
            state_snapshot = {
                "status": state.status,
                "final_output": state.final_output,
                "error_info": state.error_info,
                "error_traceback": state.error_traceback,
                "current_node_id": state.current_node_id,
                "session_id": state.session_id,
                "ai_instance_id": state.ai_instance_id,
                "interrupt_mode": ((state.input_data or {}).get("interrupt_mode") if isinstance(state.input_data, dict) else None),
            }
    except HTTPException:
        raise
    except Exception as exc:
        _log_execution_route_exception(
            trace_phase="execution.events.subscription_failed",
            route_template="/api/execution/events/{execution_id}",
            execution_id=execution_id,
            current_user=current_user,
            stage="events.bootstrap_state_lookup",
            exc=exc,
            recoverable=True,
        )
        raise HTTPException(status_code=500, detail="Execution event subscription failed") from exc

    # Terminal executions still use the journal-backed snapshot owner. The
    # subscribe-first generator below emits terminal/finality truth before the
    # stream closes instead of bypassing re-entry reconstruction.

    # 실행 중인 경우 Redis/InMemory Pub/Sub 구독
    async def event_generator():
        bus = get_event_bus()
        bus_event_count = 0
        terminal_seen = False
        last_event_type = None
        subscription = None

        try:
            async with bus:
                # Register the live subscriber before any bootstrap/session work.
                # Redis Pub/Sub and the local event bus do not retain events that
                # were published before subscriber registration.
                open_subscription = getattr(bus, "open_subscription", None)
                if callable(open_subscription):
                    subscription = await open_subscription(str(execution_id))
                else:
                    # Compatibility for test/legacy buses. Production buses expose
                    # open_subscription with a registration acknowledgement.
                    subscription = bus.subscribe(str(execution_id))

                # Close the state-read -> subscription-registration TOCTOU window
                # and construct the backend-owned re-entry projection while live
                # events remain buffered in the registered subscription.
                state_after_subscription, reentry_snapshot = await live_turn_reentry_transport.load_live_turn_reentry_after_subscription(
                    execution_id=execution_id,
                    user_id=current_user.user_id,
                    state_loader=_get_reconciled_execution_state_for_user,
                )

                yield sse.create_event(
                    "connected",
                    {
                        "execution_id": str(execution_id),
                        "status": (
                            state_after_subscription.status
                            if state_after_subscription is not None
                            else state_snapshot["status"]
                        ),
                        "current_node": (
                            state_after_subscription.current_node_id
                            if state_after_subscription is not None
                            else state_snapshot["current_node_id"]
                        ),
                    },
                )
                if reentry_snapshot is not None:
                    yield sse.create_event(
                        "execution_reentry_snapshot",
                        reentry_snapshot.to_dict(),
                        event_id=f"{execution_id}:{reentry_snapshot.journal_watermark}",
                    )
                    if reentry_snapshot.terminalized:
                        async for durable_event in live_turn_reentry_transport.iter_terminal_durable_reentry_catchup(
                            execution_id=execution_id,
                            user_id=current_user.user_id,
                            reentry_snapshot=reentry_snapshot,
                            state_loader=_get_reconciled_execution_state_for_user,
                        ):
                            yield sse.create_event(
                                str(durable_event.get("event") or "unknown"),
                                durable_event.get("data"),
                                event_id=durable_event.get("event_id"),
                            )
                        return

                # session_id is already available from the initial ownership read;
                # do not block live event draining on decorative metadata lookups.
                if state_snapshot.get("session_id"):
                    yield sse.create_event(
                        EventType.SESSION_INITIALIZED,
                        {"session_id": str(state_snapshot["session_id"])},
                    )

                bootstrap_preparing_event = (
                    _build_bootstrap_preparing_processor_start_event(
                        execution_id=execution_id,
                        state_snapshot=state_snapshot,
                    )
                    if not (
                        reentry_snapshot is not None
                        and reentry_snapshot.terminalized
                    )
                    else None
                )
                if bootstrap_preparing_event is not None:
                    yield sse.create_event(
                        bootstrap_preparing_event["event"],
                        bootstrap_preparing_event["data"],
                    )

                async for projected_event in live_turn_reentry_transport.iter_live_turn_reentry_subscription_events(
                    execution_id=execution_id,
                    user_id=current_user.user_id,
                    subscription=subscription,
                    reentry_snapshot=reentry_snapshot,
                    state_loader=_get_reconciled_execution_state_for_user,
                ):
                    bus_event_count += 1
                    event_type = str(projected_event.get("event") or "unknown")
                    last_event_type = event_type
                    yield sse.create_event(
                        event_type,
                        projected_event.get("data"),
                        event_id=projected_event.get("event_id"),
                    )
                    if is_terminal_event(event_type):
                        terminal_seen = True
                        break

        except Exception as e:
            _log_execution_route_exception(
                trace_phase="execution.events.stream_error",
                route_template="/api/execution/events/{execution_id}",
                execution_id=execution_id,
                current_user=current_user,
                stage="events.event_bus_stream",
                exc=e,
                recoverable=True,
                context_fields={
                    "bus_event_count": bus_event_count,
                    "terminal_seen": terminal_seen,
                    "last_event_type": last_event_type,
                },
            )
            yield sse.create_event(
                "event_stream_error",
                {
                    "execution_id": str(execution_id),
                    "message": str(e),
                    "source": "execution_events_router",
                    "recoverable": True,
                    "failure_stage": "events.event_bus_stream",
                    "error_type": type(e).__name__,
                },
            )

        finally:
            close_subscription = getattr(subscription, "aclose", None)
            if callable(close_subscription):
                try:
                    await close_subscription()
                except Exception as close_exc:
                    logger.debug(
                        "[Execution] SSE subscription close failed (execution_id=%s): %s",
                        execution_id,
                        close_exc,
                    )

    return EventSourceResponse(
        event_generator(),
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        ping=_resolve_execution_sse_ping_interval_seconds(),
    )


@router.websocket("/ws/{execution_id}")
async def subscribe_events_ws(
    websocket: WebSocket,
    execution_id: UUID,
):
    """Deliver one authenticated execution event stream over WebSocket."""
    await execution_websocket_transport.run_execution_websocket(
        websocket=websocket,
        execution_id=execution_id,
        authenticate=require_websocket_auth,
        event_bus_factory=get_event_bus,
        state_loader=_get_reconciled_execution_state_for_user,
        heartbeat_interval_seconds=(
            execution_websocket_io.resolve_execution_ws_heartbeat_interval_seconds()
        ),
        send_timeout_seconds=(
            execution_websocket_io.resolve_execution_ws_send_timeout_seconds()
        ),
        close_timeout_seconds=(
            execution_websocket_io.resolve_execution_ws_close_timeout_seconds()
        ),
    )


@router.get("/status/{execution_id}", response_model=ExecutionStatusResponse)
async def get_execution_status(
    execution_id: UUID,
    expand_run_cache: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    실행 상태 조회

    현재 실행 상태를 반환합니다. 폴링 방식으로 상태 확인 시 사용합니다.
    SSE 구독이 불가능한 환경에서 유용합니다.

    Returns:
        ExecutionStatusResponse: 현재 실행 상태
    """
    failure_stage = "status.state_lookup"
    try:
        state = await _get_reconciled_execution_state_for_user(db, execution_id, current_user.user_id)

        if not state:
            raise HTTPException(status_code=404, detail=f"Execution not found: {execution_id}")

        failure_stage = "status.run_cache_projection"
        run_cache = resolve_run_cache_for_response(
            state.run_cache,
            expand_external=bool(expand_run_cache),
        )
        failure_stage = "status.pending_input_projection"
        pending_input_injections = extract_execution_pending_input_injections(state.run_cache)
        pending_input_revision = extract_execution_pending_input_injection_revision(state.run_cache)
        failure_stage = "status.hitl_actionability"
        runtime_actionability = await build_execution_live_hitl_actionability(db, state=state)
        failure_stage = "status.hitl_residue"
        runtime_residue = await build_execution_hitl_residue(db, state=state)

        failure_stage = "status.response_build"
        return ExecutionStatusResponse(
            execution_id=state.execution_id,
            session_id=state.session_id,
            ai_instance_id=state.ai_instance_id,
            status=state.status,
            current_node_id=state.current_node_id,
            current_step=state.current_step,
            total_steps=state.total_steps,
            created_at=state.created_at,
            updated_at=state.updated_at,
            started_at=state.started_at,
            completed_at=state.completed_at,
            run_cache=run_cache,
            error_info=state.error_info,
            error_traceback=state.error_traceback,
            pending_input_count=len(pending_input_injections),
            pending_input_revision=pending_input_revision,
            pending_input_injections=pending_input_injections,
            pending_hitl_request=None,
            runtime_actionability=runtime_actionability,
            runtime_residue=runtime_residue,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _log_execution_route_exception(
            trace_phase="execution.status.lookup_failed",
            route_template="/api/execution/status/{execution_id}",
            execution_id=execution_id,
            current_user=current_user,
            stage=failure_stage,
            exc=exc,
            recoverable=True,
        )
        raise HTTPException(status_code=500, detail="Execution status lookup failed") from exc


@router.get(
    "/reentry/{execution_id}/journal",
    response_model=ExecutionReentryJournalPageResponse,
)
async def get_execution_reentry_journal_page(
    execution_id: UUID,
    after_seq: int = 0,
    limit: int = DEFAULT_LIVE_TURN_REENTRY_PAGE_SIZE,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Durable journal catch-up page for a live-turn `journal_gap`.

    This is the client-side counterpart of the in-stream catch-up protocol
    (`Live_Turn_Reentry_Snapshot_Catchup_SSOT.md` §7.3/§7.5): when the stream
    reports a gap or `execution_reentry_reset_required`, Studio re-requests the
    `(after_seq, tail]` range here and folds the deltas in seq order. It never
    returns a snapshot, so it can never replace already rendered live blocks.
    """
    failure_stage = "reentry_journal.state_lookup"
    try:
        state = await _get_reconciled_execution_state_for_user(db, execution_id, current_user.user_id)
        if not state:
            raise HTTPException(status_code=404, detail=f"Execution not found: {execution_id}")

        normalized_after_seq = max(0, int(after_seq))
        normalized_limit = min(max(int(limit), 1), MAX_LIVE_TURN_REENTRY_PAGE_SIZE)
        failure_stage = "reentry_journal.page_query"
        deltas = await list_live_turn_reentry_journal_page(
            db,
            execution_id=str(execution_id),
            after_seq=normalized_after_seq,
            limit=normalized_limit,
        )
        failure_stage = "reentry_journal.tail_query"
        tail_seq = int(
            await get_live_turn_reentry_journal_tail_seq(db, execution_id=str(execution_id)) or 0
        )
        next_after_seq = int(deltas[-1].seq) if deltas else normalized_after_seq
        return ExecutionReentryJournalPageResponse(
            execution_id=execution_id,
            after_seq=normalized_after_seq,
            deltas=[ExecutionReentryJournalDelta(**delta.to_dict()) for delta in deltas],
            next_after_seq=next_after_seq,
            tail_seq=tail_seq,
            has_more=next_after_seq < tail_seq,
        )
    except HTTPException:
        raise
    except Exception as exc:
        _log_execution_route_exception(
            trace_phase="execution.reentry_journal.lookup_failed",
            route_template="/api/execution/reentry/{execution_id}/journal",
            execution_id=execution_id,
            current_user=current_user,
            stage=failure_stage,
            exc=exc,
            recoverable=True,
        )
        raise HTTPException(status_code=500, detail="Execution re-entry journal lookup failed") from exc


@router.get("/result/{execution_id}", response_model=ExecutionResultResponse)
async def get_execution_result(
    execution_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    실행 결과 조회

    완료된 실행의 최종 결과를 반환합니다.
    실행이 아직 완료되지 않은 경우 에러를 반환합니다.

    Returns:
        ExecutionResultResponse: 실행 결과
    """
    state = await _get_reconciled_execution_state_for_user(db, execution_id, current_user.user_id)

    if not state:
        raise HTTPException(status_code=404, detail=f"Execution not found: {execution_id}")

    if not is_terminal_execution_status(state.status):
        raise HTTPException(status_code=400, detail=f"Execution not yet completed. Current status: {state.status}")

    processing_time_ms = None
    if state.started_at and state.completed_at:
        delta = state.completed_at - state.started_at
        processing_time_ms = int(delta.total_seconds() * 1000)

    return ExecutionResultResponse(
        execution_id=state.execution_id,
        status=state.status,
        final_output=state.final_output,
        completed_at=state.completed_at,
        processing_time_ms=processing_time_ms,
    )


@router.get("/list", response_model=ExecutionListResponse)
async def list_executions(
    ai_instance_id: UUID | None = None,
    status: str | None = None,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    실행 목록 조회

    사용자의 실행 목록을 반환합니다.
    AI 인스턴스나 상태로 필터링할 수 있습니다.

    Args:
        ai_instance_id: AI 인스턴스 ID로 필터 (선택)
        status: 상태로 필터 (선택)
        limit: 최대 개수 (기본 20)

    Returns:
        ExecutionListResponse: 실행 목록
    """
    status_filter = [status] if status else None

    if ai_instance_id:
        executions = await crud_execution_state.get_ai_instance_executions(
            db=db,
            ai_instance_id=ai_instance_id,
            user_id=current_user.user_id,
            limit=limit,
        )
    else:
        executions = await crud_execution_state.get_user_executions(
            db=db,
            user_id=current_user.user_id,
            limit=limit,
            status_filter=status_filter,
        )

    items = [
        ExecutionListItem(
            execution_id=ex.execution_id,
            ai_instance_id=ex.ai_instance_id,
            status=ex.status,
            created_at=ex.created_at,
            completed_at=ex.completed_at,
        )
        for ex in executions
    ]

    return ExecutionListResponse(
        executions=items,
        total=len(items),
    )


@router.delete("/cancel/{execution_id}", response_model=CancelExecutionResponse)
async def cancel_execution(
    execution_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    실행 취소

    pending 또는 running 상태의 실행을 취소합니다.
    이미 완료된 실행은 취소할 수 없습니다.

    Returns:
        CancelExecutionResponse: 취소 결과
    """
    # Policy owner: services/execution/execution_cancel_request.py (shared with
    # the subagent worker handle). This router only maps outcomes to HTTP.
    from kait_os_main.services.execution.execution_cancel_request import (
        CANCEL_OUTCOME_NOT_CANCELLABLE,
        CANCEL_OUTCOME_NOT_FOUND,
        CANCEL_OUTCOME_SIGNAL_FAILED,
        CANCEL_OUTCOME_STATE_CHANGED,
        request_execution_cancel,
    )

    outcome = await request_execution_cancel(
        db,
        execution_id=execution_id,
        user_id=current_user.user_id,
        reason="user_cancelled",
        message="User cancelled",
        source="execution_router_cancel",
        actor={
            "kind": "owner",
            "id": str(current_user.user_id),
            "surface": "execution_router_cancel",
        },
    )
    if outcome.kind == CANCEL_OUTCOME_NOT_FOUND:
        raise HTTPException(status_code=404, detail=f"Execution not found: {execution_id}")
    if outcome.kind == CANCEL_OUTCOME_NOT_CANCELLABLE:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot cancel execution. Current status: {outcome.status_before}",
        )
    if outcome.kind == CANCEL_OUTCOME_STATE_CHANGED:
        raise HTTPException(status_code=400, detail="Execution changed state before cancellation")
    if outcome.kind == CANCEL_OUTCOME_SIGNAL_FAILED:
        raise HTTPException(
            status_code=503,
            detail="Cancellation signal could not be delivered; execution remains active",
        )

    return CancelExecutionResponse(
        execution_id=execution_id,
        cancelled=True,
        message="Execution cancelled successfully",
    )


@router.post("/inject/{execution_id}", response_model=ExecutionInputInjectionResponse)
async def inject_execution_input(
    execution_id: UUID,
    request: ExecutionInputInjectionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """실행 중인 파이프라인에 사용자 입력 주입 요청을 큐잉한다.

    텍스트/UCF ``user_message``만 받는다. 실행 중인 턴은 첨부를 모델에 보여 줄 수
    없으므로, 비어 있지 않은 ``attachments``는 아무것도 큐잉하지 않고
    422 ``live_input_attachments_unsupported``로 거절한다(파일은 다음 턴으로 보낸다).
    """
    state = await _get_reconciled_execution_state_for_user(db, execution_id, current_user.user_id)
    if not state:
        raise HTTPException(status_code=404, detail=f"Execution not found: {execution_id}")

    payload = {
        "user_message": request.user_message,
        "attachments": request.attachments or [],
        "metadata": request.metadata or {},
    }

    text_preview = extract_text(request.user_message).strip()
    has_message_payload = False
    if isinstance(request.user_message, str):
        has_message_payload = bool(request.user_message.strip())
    elif isinstance(request.user_message, list):
        has_message_payload = len(request.user_message) > 0
    elif isinstance(request.user_message, dict):
        has_message_payload = len(request.user_message) > 0
    else:
        has_message_payload = request.user_message is not None

    if not has_message_payload and not payload["attachments"]:
        raise HTTPException(status_code=400, detail="Injection payload is empty")

    if state.status != ExecutionStatus.RUNNING:
        if is_terminal_execution_status(state.status) and not payload["attachments"]:
            try:
                retry = await read_closed_owner_steering_attempt(
                    db=db, state=state, owner_user_id=current_user.user_id,
                    user_message=request.user_message, metadata=request.metadata,
                )
            except DurableTransitionConflict as exc:
                raise HTTPException(status_code=409, detail="actor_input_command_conflict") from exc
            except DurableTransitionVerificationRequired as exc:
                raise HTTPException(status_code=503, detail="actor_input_command_verification_required") from exc
            if retry == "already_consumed":
                return ExecutionInputInjectionResponse(
                    execution_id=execution_id, accepted=True, pending_count=0,
                    message="Input injection request already consumed", reason="already_consumed",
                )
            if retry == PERSONAL_STEERING_NOT_APPLIED_TERMINAL:
                raise HTTPException(status_code=409, detail=retry)
            if retry == "verification_required":
                raise HTTPException(status_code=503, detail="actor_input_command_verification_required")
        raise HTTPException(
            status_code=409,
            detail=f"Execution is not running. Current status: {state.status}",
        )

    dispatch_result = await dispatch_existing_execution_input_wake(
        execution_id=execution_id,
        user_message=request.user_message,
        attachments=request.attachments or [],
        metadata=request.metadata or {},
        source=PERSONAL_OWNER_STEERING_SOURCE,
        owner_user_id=current_user.user_id,
    )
    if not dispatch_result.accepted:
        if dispatch_result.reason in {
            "pending_input_queue_full",
            "pending_input_identity_conflict",
            "actor_input_command_conflict",
            PERSONAL_STEERING_NOT_APPLIED_TERMINAL,
        }:
            status_code = 409
        elif dispatch_result.reason == LIVE_INPUT_ATTACHMENTS_UNSUPPORTED_REASON:
            # The running turn cannot show attachments to the model; nothing was
            # queued, so the client keeps the message for the next turn instead
            # of treating a text-only delivery as success.
            status_code = 422
        else:
            status_code = 503
        raise HTTPException(
            status_code=status_code,
            detail=dispatch_result.reason,
        )

    pending_count = dispatch_result.pending_count
    logger.info(
        "[Execution] Input injection request queued: execution=%s backend=%s text_len=%s attachments=%s pending=%s",
        execution_id,
        dispatch_result.backend,
        len(text_preview),
        len(payload["attachments"]),
        pending_count,
    )
    return ExecutionInputInjectionResponse(
        execution_id=execution_id,
        accepted=True,
        pending_count=pending_count,
        message="Input injection request queued",
    )
