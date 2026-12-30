# 파일명: routers/triggers.py
"""트리거 시스템 API 엔드포인트"""

import logging
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.events import EventType
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_or_404, verify_ownership
from kait_os_main.schemas.cognitive_architecture import (
    TriggerDefinition,
    instance_triggers_enabled,
    is_trigger_exhausted,
    parse_trigger_definitions,
)
from kait_os_main.services.events.event_bus_listener_service import sanitize_public_event_payload
from kait_os_main.services.events.trigger_execution_service import (
    TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY,
    TriggerExecutionService,
    build_trigger_execution_events_url,
    build_trigger_execution_status_url,
)
from kait_os_main.services.events.trigger_loader_service import (
    TriggerLoaderService,
    get_trigger_loader_service,
    request_trigger_runtime_reload,
    resolve_trigger_runtime_registration,
    should_register_trigger_runtime_in_process,
)
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()

# 트리거 실행 서비스 싱글톤
_trigger_execution: TriggerExecutionService | None = None


def get_trigger_loader() -> TriggerLoaderService:
    """트리거 로더 서비스 싱글톤 반환 (startup 시 초기화된 인스턴스 사용)"""
    return get_trigger_loader_service()


def get_trigger_execution() -> TriggerExecutionService:
    """트리거 실행 서비스 싱글톤 반환"""
    global _trigger_execution
    if _trigger_execution is None:
        _trigger_execution = TriggerExecutionService()
    return _trigger_execution


# === Request/Response Schemas ===


class TriggerFireRequest(BaseModel):
    """트리거 수동 발동 요청"""

    user_input: Any | None = Field(default="", description="사용자 입력 (텍스트/UCF/JSON)")
    input_type: str | None = Field(default=None, description="입력 타입 (미지정 시 자동 감지)")
    attachments: list[Any] | None = Field(default=None, description="첨부파일")
    session_id: str | None = Field(default=None, description="기존 채팅 세션 ID(UUID)")
    world_session_id: str | None = Field(default=None, description="월드 세션 ID(UUID)")
    extra: dict[str, Any] | None = Field(default=None, description="추가 페이로드")


class TriggerFireResponse(BaseModel):
    """트리거 발동 응답"""

    status: str
    reason: str | None = None
    trigger_id: str
    ai_instance_id: str
    session_id: str
    execution_id: str | None = None
    events_url: str | None = None
    status_url: str | None = None
    execution_status: str
    delivery_status: str
    message: str


class TriggerStatusResponse(BaseModel):
    """트리거 상태 응답"""

    trigger_id: str
    type: str
    config: dict[str, Any]
    role: str
    enabled: bool
    max_invocations: int | None = None
    remaining_invocations: int | None = None
    is_exhausted: bool = False
    is_registered: bool
    registration: dict[str, Any] | None = None


class TriggerListResponse(BaseModel):
    """트리거 목록 응답"""

    ai_instance_id: str
    triggers: list[dict[str, Any]]
    count: int
    triggers_enabled: bool


class TriggerGateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class TriggerGateResponse(BaseModel):
    ai_instance_id: str
    triggers_enabled: bool
    runtime_synced: bool


class TriggerDefinitionsReplaceRequest(BaseModel):
    """Replace persisted trigger definitions without replacing graph fields."""

    triggers: list[dict[str, Any]] = Field(default_factory=list)


class EventEmitRequest(BaseModel):
    """이벤트 발행 요청"""

    topic: str = Field(..., min_length=1, description="이벤트 토픽")
    payload: dict[str, Any] = Field(default_factory=dict, description="이벤트 페이로드")


class EventEmitResponse(BaseModel):
    """이벤트 발행 응답"""

    status: str
    topic: str
    subscribers_notified: int


class SchedulerStatusResponse(BaseModel):
    """스케줄러 상태 응답"""

    scheduler_available: bool
    registered_jobs: dict[str, Any]
    job_count: int


class EventBusSubscriptionsResponse(BaseModel):
    """이벤트 버스 구독 목록 응답."""

    topics: list[str]
    subscriptions: dict[str, int]
    total_subscriptions: int


def _resolve_trigger_role(trigger_type: str, config: dict[str, Any]) -> str:
    normalized_type = (trigger_type or "").lower()
    if normalized_type == "schedule":
        schedule_kind = str(config.get("schedule_kind") or "cron").lower()
        if schedule_kind == "interval":
            return "periodic_interval_dispatch"
        return "cron_based_dispatch"
    if normalized_type in {"event_bus", "event"}:
        return "event_topic_subscriber"
    if normalized_type == "webhook":
        return "external_http_webhook_entrypoint"
    return "manual_or_api_dispatch"


def _serialize_trigger(trigger: Any) -> dict[str, Any]:
    payload = trigger.model_dump() if hasattr(trigger, "model_dump") else dict(trigger)
    config = payload.get("config")
    if not isinstance(config, dict):
        config = {}
    payload["config"] = config
    payload["enabled"] = coerce_bool_value(payload.get("enabled"), default=True)
    payload["is_exhausted"] = is_trigger_exhausted(payload)
    payload["role"] = _resolve_trigger_role(str(payload.get("type") or ""), config)
    return payload


async def _sync_trigger_registrations(
    instance: AIInstance, *, source: str
) -> tuple[list[TriggerDefinition], bool]:
    """Confirm projection of the current definitions, not future execution or job ownership."""
    enabled = instance_triggers_enabled(instance)
    expected = [
        trigger for trigger in parse_trigger_definitions(instance.cognitive_pipeline)
        if enabled and trigger.enabled and not is_trigger_exhausted(trigger)
    ]
    expected_ids = sorted(trigger.trigger_id for trigger in expected)
    if should_register_trigger_runtime_in_process()[0]:
        registered = await get_trigger_loader().load_triggers_for_instance(instance)
        return registered, sorted(trigger.trigger_id for trigger in registered) == expected_ids

    ack = await request_trigger_runtime_reload(
        ai_instance_id=instance.ai_instance_id, user_id=instance.user_id, source=source
    )
    ids = ack.get("registered_trigger_ids")
    if not (ack.get("success") and ack.get("acknowledged") and isinstance(ids, list)):
        return [], False
    synced = ack.get("triggers_enabled") is enabled and sorted(ids) == expected_ids
    return [trigger for trigger in expected if trigger.trigger_id in ids], synced

# === API Endpoints ===


@router.get("/ai-instances/{ai_instance_id}/triggers", response_model=TriggerListResponse)
async def list_triggers(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """AI Instance에 정의된 모든 트리거 목록을 조회합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    # cognitive_pipeline에서 트리거 파싱
    pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
    triggers = parse_trigger_definitions(pipeline)

    return TriggerListResponse(
        ai_instance_id=str(ai_instance_id),
        triggers_enabled=instance_triggers_enabled(ai_instance),
        triggers=[_serialize_trigger(t) for t in triggers],
        count=len(triggers),
    )


@router.put("/ai-instances/{ai_instance_id}/trigger-gate", response_model=TriggerGateResponse)
async def set_trigger_gate(
    ai_instance_id: UUID,
    request: TriggerGateRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    """Pause/resume new admissions for one owned AI, never toggle individual definitions."""
    user_id = current_user.user_id
    try:
        instance = await crud_cognitive_architecture.set_ai_trigger_gate(
            db, ai_instance_id=ai_instance_id, user_id=user_id, enabled=request.enabled
        )
        if instance is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    # A projection failure after commit cannot undo the admission gate. Give
    # Studio an explicit retry signal rather than claiming a rollback.
    synced = False
    enabled = request.enabled
    try:
        await db.refresh(instance)
        enabled = instance_triggers_enabled(instance)
        _, synced = await _sync_trigger_registrations(instance, source="studio_trigger_gate")
    except Exception:
        logger.exception("Trigger gate committed but projection failed: AI=%s", ai_instance_id)

    response = TriggerGateResponse(ai_instance_id=str(ai_instance_id), triggers_enabled=enabled, runtime_synced=synced)
    logger.info(
        "[TriggerAudit] action=gate ai_instance_id=%s user_id=%s enabled=%s synced=%s",
        ai_instance_id, user_id, enabled, synced,
    )
    try:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        await get_state_event_channel().publish_scoped(
            user_id=str(user_id), owner_profile_id=str(ai_instance_id),
            event={"event": EventType.STATE_UPDATE.value, "data": {"target": "triggers", **response.model_dump()}},
        )
    except Exception:
        logger.warning("Could not publish trigger gate change: AI=%s", ai_instance_id, exc_info=True)
    return response


@router.put("/ai-instances/{ai_instance_id}/triggers", response_model=TriggerListResponse)
async def replace_trigger_definitions(
    ai_instance_id: UUID,
    request: TriggerDefinitionsReplaceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Atomically replace trigger definitions while preserving current graph fields."""

    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    normalized = parse_trigger_definitions({"triggers": request.triggers})
    serialized = [trigger.model_dump(mode="json", exclude_none=True) for trigger in normalized]
    previous_definitions = parse_trigger_definitions(getattr(ai_instance, "cognitive_pipeline", {}) or {})
    previous_enabled_by_id = {trigger.trigger_id: trigger.enabled for trigger in previous_definitions}
    if len(serialized) != len(request.triggers):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="트리거 정의에 유효하지 않거나 중복된 항목이 있습니다.",
        )

    try:
        updated = await crud_cognitive_architecture.update_ai_instance_trigger_definitions(
            db,
            ai_instance_id,
            triggers=serialized,
        )
        if updated is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")
        await db.commit()
        await db.refresh(updated)

        loader = get_trigger_loader()
        registered = await loader.load_triggers_for_instance(updated)
        registered_ids = {trigger.trigger_id for trigger in registered}
        response_triggers = parse_trigger_definitions(getattr(updated, "cognitive_pipeline", {}) or {})
        logger.info(
            "[TriggerAudit] action=replace_definitions ai_instance_id=%s user_id=%s trigger_count=%s registered_count=%s",
            ai_instance_id,
            current_user.user_id,
            len(response_triggers),
            len(registered_ids),
        )
        for trigger in response_triggers:
            previous_enabled = previous_enabled_by_id.get(trigger.trigger_id)
            log = logger.warning if previous_enabled is False and trigger.enabled is True else logger.info
            log(
                "[TriggerAudit] action=replace_definition ai_instance_id=%s user_id=%s trigger_id=%s old_enabled=%s new_enabled=%s",
                ai_instance_id,
                current_user.user_id,
                trigger.trigger_id,
                previous_enabled,
                trigger.enabled,
            )
        return TriggerListResponse(
            ai_instance_id=str(ai_instance_id),
            triggers_enabled=instance_triggers_enabled(updated),
            triggers=[_serialize_trigger(trigger) for trigger in response_triggers],
            count=len(response_triggers),
        )
    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        logger.exception("트리거 정의 저장 실패: %s", ai_instance_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"트리거 정의 저장 실패: {exc}",
        ) from exc


@router.get("/ai-instances/{ai_instance_id}/triggers/{trigger_id}", response_model=TriggerStatusResponse)
async def get_trigger_status(
    ai_instance_id: UUID,
    trigger_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """특정 트리거의 상태를 조회합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    # 트리거 찾기
    pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
    triggers = parse_trigger_definitions(pipeline)

    target_trigger = None
    for t in triggers:
        if t.trigger_id == trigger_id:
            target_trigger = t
            break

    if not target_trigger:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"트리거 '{trigger_id}'를 찾을 수 없습니다.")

    registration: dict[str, Any] | None = None

    # 스케줄러에 등록된 job 확인 (schedule 타입인 경우)
    is_enabled = coerce_bool_value(getattr(target_trigger, "enabled", True), default=True)
    is_exhausted = is_trigger_exhausted(target_trigger)
    is_registered = is_enabled and not is_exhausted
    if not instance_triggers_enabled(ai_instance):
        is_registered = False
        registration = {"reason": "ai_triggers_paused"}
    elif not is_enabled:
        registration = {"reason": "disabled"}
    elif is_exhausted:
        registration = {"reason": "invocation_limit_exhausted"}
    elif target_trigger.type.lower() == "schedule":
        loader = get_trigger_loader()
        is_registered, registration = resolve_trigger_runtime_registration(
            ai_instance_id=ai_instance_id,
            trigger_id=trigger_id,
            trigger_type=target_trigger.type,
            config=target_trigger.config,
            enabled=is_enabled,
            exhausted=is_exhausted,
            loader=loader,
        )

    return TriggerStatusResponse(
        trigger_id=target_trigger.trigger_id,
        type=target_trigger.type,
        config=target_trigger.config,
        role=_resolve_trigger_role(target_trigger.type, target_trigger.config or {}),
        enabled=is_enabled,
        max_invocations=getattr(target_trigger, "max_invocations", None),
        remaining_invocations=getattr(target_trigger, "remaining_invocations", None),
        is_exhausted=is_exhausted,
        is_registered=is_registered,
        registration=registration,
    )


@router.post("/ai-instances/{ai_instance_id}/triggers/{trigger_id}/fire", response_model=TriggerFireResponse)
async def fire_trigger(
    ai_instance_id: UUID,
    trigger_id: str,
    request: TriggerFireRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """트리거를 수동으로 발동합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    # 트리거 찾기
    pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
    triggers = parse_trigger_definitions(pipeline)

    target_trigger = None
    for t in triggers:
        if t.trigger_id == trigger_id:
            target_trigger = t
            break

    if not target_trigger:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"트리거 '{trigger_id}'를 찾을 수 없습니다.")

    if not instance_triggers_enabled(ai_instance):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="이 AI의 트리거 실행이 일시정지되어 있습니다.")
    if not coerce_bool_value(getattr(target_trigger, "enabled", True), default=True):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"트리거 '{trigger_id}'가 비활성화되어 있습니다.",
        )
    if is_trigger_exhausted(target_trigger):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"트리거 '{trigger_id}'는 남은 호출 횟수가 0회입니다.",
        )

    requested_session_id: UUID | None = None
    if request.session_id:
        try:
            requested_session_id = UUID(request.session_id)
        except ValueError:
            logger.warning(
                "Invalid trigger fire session_id '%s'. A new session id will be generated.",
                request.session_id,
            )
    if requested_session_id is None:
        requested_session_id = uuid4()

    session_preview = TriggerExecutionService.preview_trigger_session_binding(
        trigger_config=target_trigger.config,
        user_id=current_user.user_id,
        ai_instance_id=ai_instance_id,
        requested_session_id=requested_session_id,
    )
    resolved_session_id = session_preview["session_id"]

    # 페이로드 구성
    payload: dict[str, Any] = {
        "user_input": request.user_input if request.user_input is not None else "",
        "session_id": str(resolved_session_id),
    }
    if request.input_type is not None:
        payload["input_type"] = request.input_type
    if request.attachments:
        payload["attachments"] = request.attachments
    if request.world_session_id:
        payload["world_session_id"] = request.world_session_id
    if request.extra:
        reserved_keys = {
            "user_input",
            "input_type",
            "attachments",
            "session_id",
            "world_session_id",
            TRIGGER_DISPATCH_EXECUTION_ID_PAYLOAD_KEY,
        }
        for key, value in request.extra.items():
            if key in reserved_keys:
                continue
            payload[key] = value

    try:
        admission = await get_trigger_execution().dispatch_trigger(
            ai_instance_id,
            target_trigger,
            payload,
            expected_gate=getattr(ai_instance, "trigger_gate_changed_at", None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("트리거 admission 실패: %s", trigger_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"트리거 실행 실패: {exc}",
        ) from exc

    if not isinstance(admission, dict):
        logger.error("Trigger admission returned an invalid outcome: trigger=%s outcome=%r", trigger_id, admission)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="트리거 실행 결과를 확인하지 못했습니다.",
        )

    admission_status = str(admission.get("status") or "").strip().lower()
    admission_reason = str(admission.get("reason") or "").strip() or None
    admitted_session_id = admission.get("session_id")
    if admitted_session_id is not None:
        try:
            resolved_session_id = UUID(str(admitted_session_id))
        except (TypeError, ValueError) as exc:
            logger.error(
                "Trigger admission returned an invalid session identity: trigger=%s session=%r",
                trigger_id,
                admitted_session_id,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="트리거 실행 세션을 확인하지 못했습니다.",
            ) from exc

    if admission_status == "failed":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="트리거 실행을 큐에 등록하지 못했습니다.",
        )

    if admission_status.startswith("skipped_"):
        return TriggerFireResponse(
            status=admission_status,
            reason=admission_reason,
            trigger_id=trigger_id,
            ai_instance_id=str(ai_instance_id),
            session_id=str(resolved_session_id),
            execution_id=None,
            events_url=None,
            status_url=None,
            execution_status="skipped",
            delivery_status="not_dispatched",
            message=f"트리거 '{trigger_id}' 실행이 전송되지 않았습니다.",
        )

    if admission_status != "queued" or admission.get("execution_id") is None:
        logger.error(
            "Trigger admission did not provide a durable queued identity: trigger=%s outcome=%r",
            trigger_id,
            admission,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="트리거 실행이 큐에 등록되었는지 확인하지 못했습니다.",
        )

    try:
        trigger_execution_id = UUID(str(admission["execution_id"]))
    except (TypeError, ValueError) as exc:
        logger.error(
            "Trigger admission returned an invalid execution identity: trigger=%s execution=%r",
            trigger_id,
            admission.get("execution_id"),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="트리거 실행 식별자를 확인하지 못했습니다.",
        ) from exc

    events_url = str(admission.get("events_url") or build_trigger_execution_events_url(trigger_execution_id))
    status_url = str(admission.get("status_url") or build_trigger_execution_status_url(trigger_execution_id))
    return TriggerFireResponse(
        status="queued",
        reason=admission_reason,
        trigger_id=trigger_id,
        ai_instance_id=str(ai_instance_id),
        session_id=str(resolved_session_id),
        execution_id=str(trigger_execution_id),
        events_url=events_url,
        status_url=status_url,
        execution_status="queued",
        delivery_status="pending",
        message=f"트리거 '{trigger_id}' 실행이 큐에 등록되었습니다.",
    )


@router.post("/ai-instances/{ai_instance_id}/triggers/reload")
async def reload_triggers(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """AI Instance의 트리거를 다시 로드합니다."""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    try:
        registered, synced = await _sync_trigger_registrations(ai_instance, source="studio_trigger_reload")
        return {
            "status": "reloaded",
            "runtime_synced": synced,
            "ai_instance_id": str(ai_instance_id),
            "count": len(registered),
            "triggers": [_serialize_trigger(t) for t in registered],
        }
    except Exception as e:
        logger.exception(f"트리거 리로드 실패: {ai_instance_id}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"트리거 리로드 실패: {str(e)}")


@router.post("/events/emit", response_model=EventEmitResponse)
async def emit_event(request: EventEmitRequest, current_user: User = Depends(get_current_active_user)):
    """이벤트 버스에 이벤트를 발행합니다. (EventBus 트리거 테스트용)"""
    try:
        loader = get_trigger_loader()
        event_bus = loader.get_event_bus_listener()
        safe_payload = sanitize_public_event_payload(request.payload)
        subscriber_count = await event_bus.emit_for_user(
            request.topic,
            safe_payload,
            user_id=current_user.user_id,
        )

        return EventEmitResponse(status="emitted", topic=request.topic, subscribers_notified=subscriber_count)
    except Exception as e:
        logger.exception(f"이벤트 발행 실패: {request.topic}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"이벤트 발행 실패: {str(e)}")


@router.get("/scheduler/status", response_model=SchedulerStatusResponse)
@router.get("/triggers/scheduler/status", response_model=SchedulerStatusResponse, include_in_schema=False)
async def get_scheduler_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """스케줄러 상태를 조회합니다."""
    loader = get_trigger_loader()
    scheduler = loader.get_scheduler_service()
    owned_ai_instances = await crud_cognitive_architecture.list_ai_instances(db, current_user.user_id)
    owned_ai_instance_ids = {
        str(ai_instance.ai_instance_id).strip()
        for ai_instance in owned_ai_instances
        if getattr(ai_instance, "ai_instance_id", None) is not None
    }
    jobs = {
        job_id: metadata
        for job_id, metadata in scheduler.list_jobs(active_only=False).items()
        if isinstance(metadata, dict)
        and str(metadata.get("ai_instance_id") or "").strip() in owned_ai_instance_ids
    }

    return SchedulerStatusResponse(
        scheduler_available=scheduler.scheduler_available, registered_jobs=jobs, job_count=len(jobs)
    )


@router.get("/event-bus/subscriptions", response_model=EventBusSubscriptionsResponse)
@router.get(
    "/triggers/event-bus/subscriptions",
    response_model=EventBusSubscriptionsResponse,
    include_in_schema=False,
)
async def get_event_bus_subscriptions(current_user: User = Depends(get_current_active_user)):
    """이벤트 버스 구독 목록을 조회합니다."""
    loader = get_trigger_loader()
    event_bus = loader.get_event_bus_listener()

    subscriptions = event_bus.list_subscription_counts_for_user(current_user.user_id)

    return {
        "topics": list(subscriptions.keys()),
        "subscriptions": subscriptions,
        "total_subscriptions": sum(subscriptions.values()),
    }
