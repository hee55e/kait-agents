# 파일명: routers/webhooks.py
"""웹훅 수신 엔드포인트 - 외부 서비스에서 KAIT로 신호를 보냅니다.

이 엔드포인트는 **인증 없이** 접근 가능합니다.
대신 서명 검증으로 요청의 무결성을 확인합니다.

사용 예:
    GitHub: POST /api/v1/webhooks/{ai_instance_id}/{trigger_id}
            X-Hub-Signature-256: sha256=abc123...

    Stripe: POST /api/v1/webhooks/{ai_instance_id}/{trigger_id}
            Stripe-Signature: t=123,v1=abc...

    Custom: POST /api/v1/webhooks/{ai_instance_id}/{trigger_id}
            X-Webhook-Signature: sha256=abc123...
"""

import logging
from datetime import datetime
from functools import partial
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.cognitive_architecture import (
    instance_triggers_enabled,
    is_trigger_exhausted,
    parse_trigger_definitions,
)
from kait_os_main.services.events.trigger_execution_service import TriggerExecutionService
from kait_os_main.services.events.webhook_service import get_webhook_service
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


# === Response Schemas ===


class WebhookResponse(BaseModel):
    """웹훅 처리 응답."""

    status: str
    webhook_id: str
    message: str


class WebhookListResponse(BaseModel):
    """웹훅 목록 응답."""

    webhooks: dict[str, dict[str, Any]]
    count: int


class WebhookInfoResponse(BaseModel):
    """웹훅 정보 응답."""

    webhook_id: str
    ai_instance_id: str
    trigger_id: str
    endpoint_url: str
    has_secret: bool
    signature_header: str


async def _resolve_webhook_trigger(
    db: AsyncSession,
    *,
    ai_instance_id: UUID,
    trigger_id: str,
    require_enabled: bool,
    disabled_status_code: int,
):
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")

    pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
    triggers = parse_trigger_definitions(pipeline)

    for trigger in triggers:
        if trigger.trigger_id != trigger_id or trigger.type.lower() != "webhook":
            continue
        if require_enabled and (not instance_triggers_enabled(ai_instance) or not getattr(trigger, "enabled", True)):
            detail = (
                f"웹훅 트리거 '{trigger_id}'가 비활성화되어 있습니다."
                if disabled_status_code != status.HTTP_404_NOT_FOUND
                else f"웹훅 트리거 '{trigger_id}'를 찾을 수 없습니다."
            )
            raise HTTPException(status_code=disabled_status_code, detail=detail)
        if require_enabled and is_trigger_exhausted(trigger):
            detail = (
                f"웹훅 트리거 '{trigger_id}'는 남은 호출 횟수가 0회입니다."
                if disabled_status_code != status.HTTP_404_NOT_FOUND
                else f"웹훅 트리거 '{trigger_id}'를 찾을 수 없습니다."
            )
            raise HTTPException(status_code=disabled_status_code, detail=detail)
        return ai_instance, trigger

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"웹훅 트리거 '{trigger_id}'를 찾을 수 없습니다.",
    )


async def _ensure_registered_webhook(
    *,
    ai_instance_id: UUID,
    trigger,
    expected_gate: datetime | None,
):
    webhook_id = f"{ai_instance_id}:{trigger.trigger_id}"
    webhook_service = get_webhook_service()
    execution_service = TriggerExecutionService()
    await webhook_service.register_webhook(
        ai_instance_id=ai_instance_id,
        trigger=trigger,
        dispatch=partial(execution_service.dispatch_trigger, expected_gate=expected_gate),
    )
    webhook = webhook_service.get_webhook(webhook_id)
    if webhook is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="웹훅을 찾을 수 없습니다.")
    return webhook_service, webhook_id, webhook


# === Public Webhook Endpoint (No Auth Required) ===


@router.post("/{ai_instance_id}/{trigger_id}")
async def receive_webhook(
    ai_instance_id: UUID,
    trigger_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """외부 서비스에서 웹훅을 수신합니다.

    **인증 없이 접근 가능** - 서명으로 검증합니다.

    서명 검증 순서:
    1. X-Webhook-Signature (기본)
    2. X-Hub-Signature-256 (GitHub)
    3. Stripe-Signature (Stripe)
    """
    ai_instance, target_trigger = await _resolve_webhook_trigger(
        db,
        ai_instance_id=ai_instance_id,
        trigger_id=trigger_id,
        require_enabled=True,
        disabled_status_code=status.HTTP_404_NOT_FOUND,
    )
    # Finish the asynchronous body read before binding this request's callback.
    # The gate captured at ingress is still checked by the admission service.
    body = await request.body()
    webhook_service, webhook_id, webhook = await _ensure_registered_webhook(
        ai_instance_id=ai_instance_id,
        trigger=target_trigger,
        expected_gate=getattr(ai_instance, "trigger_gate_changed_at", None),
    )

    # Public webhook ingress always requires an explicitly configured secret.
    # Signed external data is still untrusted event content, but an unsigned
    # endpoint must not be an implicit anonymous trigger authority.
    if not webhook.secret:
        logger.warning("Rejected unsigned webhook without configured secret: %s", webhook_id)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="웹훅 서명이 구성되지 않았습니다.")

    signature = _extract_signature(request, webhook.signature_header)
    if not signature:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=f"서명 헤더 '{webhook.signature_header}'가 필요합니다."
        )

    if not webhook_service.verify_signature(webhook_id, body, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="서명 검증 실패")

    # 페이로드 파싱. Object payloads only: scalar/list JSON cannot become
    # trigger metadata and malformed bodies stay nested as untrusted event data.
    try:
        if body:
            import json

            parsed_payload = json.loads(body)
            payload = parsed_payload if isinstance(parsed_payload, dict) else {"value": parsed_payload}
        else:
            payload = {}
    except Exception:
        payload = {"raw_body": body.decode("utf-8", errors="replace")}

    # 쿼리 파라미터 추가
    if request.query_params:
        payload["_query_params"] = dict(request.query_params)

    # 웹훅 디스패치
    success = await webhook_service.dispatch_webhook(webhook_id, payload)

    if not success:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="웹훅 처리 실패")

    return WebhookResponse(status="received", webhook_id=webhook_id, message="웹훅이 성공적으로 처리되었습니다.")


def _extract_signature(request: Request, preferred_header: str) -> str | None:
    """서명 헤더 추출 (여러 형식 지원)."""
    headers_to_check = [
        preferred_header,
        "X-Webhook-Signature",
        "X-Hub-Signature-256",  # GitHub
        "X-Hub-Signature",  # GitHub (SHA1, deprecated)
        "Stripe-Signature",  # Stripe
    ]

    for header in headers_to_check:
        value = request.headers.get(header)
        if value:
            return value

    return None


# === Admin Endpoints (Auth Required) ===


@router.get("/list", response_model=WebhookListResponse)
async def list_all_webhooks(
    current_user: User = Depends(get_current_active_user),
):
    """등록된 모든 웹훅 목록을 조회합니다 (admin only)."""
    if not bool(getattr(current_user, "is_admin", False)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="관리자 권한이 필요합니다.")
    webhook_service = get_webhook_service()
    webhooks = webhook_service.list_webhooks()

    return WebhookListResponse(webhooks=webhooks, count=len(webhooks))


@router.get("/ai-instances/{ai_instance_id}", response_model=WebhookListResponse)
async def list_webhooks_for_ai(
    ai_instance_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """특정 AI Instance의 웹훅 목록을 조회합니다."""
    # 소유권 확인
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")

    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 AI 인스턴스에 접근할 권한이 없습니다.")

    webhook_service = get_webhook_service()
    webhooks = webhook_service.list_webhooks_for_ai(ai_instance_id)

    return WebhookListResponse(webhooks=webhooks, count=len(webhooks))


@router.get("/info/{ai_instance_id}/{trigger_id}", response_model=WebhookInfoResponse)
async def get_webhook_info(
    ai_instance_id: UUID,
    trigger_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """웹훅 상세 정보 및 엔드포인트 URL을 조회합니다."""
    # 소유권 확인
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")

    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 AI 인스턴스에 접근할 권한이 없습니다.")

    webhook_id = f"{ai_instance_id}:{trigger_id}"
    webhook_service = get_webhook_service()
    webhook = webhook_service.get_webhook(webhook_id)

    # 웹훅이 없으면 트리거에서 정보 조회
    has_secret = False
    signature_header = "X-Webhook-Signature"

    if webhook:
        has_secret = webhook.secret is not None
        signature_header = webhook.signature_header
    else:
        # 트리거 정의에서 조회
        pipeline = getattr(ai_instance, "cognitive_pipeline", {}) or {}
        triggers = parse_trigger_definitions(pipeline)

        for t in triggers:
            if t.trigger_id == trigger_id and t.type.lower() == "webhook":
                has_secret = bool(t.config.get("secret"))
                signature_header = t.config.get("signature_header", "X-Webhook-Signature")
                break
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"웹훅 트리거 '{trigger_id}'를 찾을 수 없습니다."
            )

    # 엔드포인트 URL 구성
    base_url = str(request.base_url).rstrip("/")
    endpoint_url = f"{base_url}/api/v1/webhooks/{ai_instance_id}/{trigger_id}"

    return WebhookInfoResponse(
        webhook_id=webhook_id,
        ai_instance_id=str(ai_instance_id),
        trigger_id=trigger_id,
        endpoint_url=endpoint_url,
        has_secret=has_secret,
        signature_header=signature_header,
    )


@router.post("/test/{ai_instance_id}/{trigger_id}")
async def test_webhook(
    ai_instance_id: UUID,
    trigger_id: str,
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """웹훅을 테스트합니다 (인증 필요, 서명 검증 생략)."""
    # 소유권 확인
    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 인스턴스를 찾을 수 없습니다.")

    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 AI 인스턴스에 접근할 권한이 없습니다.")

    ai_instance, target_trigger = await _resolve_webhook_trigger(
        db,
        ai_instance_id=ai_instance_id,
        trigger_id=trigger_id,
        require_enabled=True,
        disabled_status_code=status.HTTP_409_CONFLICT,
    )
    webhook_service, webhook_id, _ = await _ensure_registered_webhook(
        ai_instance_id=ai_instance_id,
        trigger=target_trigger,
        expected_gate=getattr(ai_instance, "trigger_gate_changed_at", None),
    )

    # 디스패치 (서명 검증 생략)
    success = await webhook_service.dispatch_webhook(webhook_id, payload)

    if not success:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="웹훅 테스트 실패")

    return WebhookResponse(status="tested", webhook_id=webhook_id, message="웹훅 테스트가 성공적으로 완료되었습니다.")
