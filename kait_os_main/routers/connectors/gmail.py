from __future__ import annotations

import json
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from kait_os_main.db_models.user import User
from kait_os_main.services.gmail import GmailWatchServiceError, get_gmail_watch_service
from kait_os_main.services.system.authn import get_current_user

router = APIRouter(prefix="/connectors/gmail")

MAX_PUSH_BODY_BYTES = 256 * 1024


class GmailWatchEnableRequest(BaseModel):
    connector_instance_id: UUID
    topic_name: str = Field(..., min_length=1, max_length=1024)
    subscription_name: str = Field(..., min_length=1, max_length=1024)
    audience: str = Field(..., min_length=1, max_length=2048)
    service_account_email: str = Field(..., min_length=3, max_length=320)
    ai_instance_id: UUID
    trigger_id: str = Field(..., min_length=1, max_length=255)
    recovery_query: str = Field(default="", max_length=2048)
    recovery_label_ids: list[str] = Field(default_factory=list, max_length=20)
    watch_label_ids: list[str] = Field(default_factory=list, max_length=20)
    label_filter_behavior: Literal["include", "exclude"] = "include"


class GmailWatchSyncRequest(BaseModel):
    connector_instance_id: UUID


def _http_error(exc: GmailWatchServiceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.public_detail())


def _bearer_token(request: Request) -> str:
    authorization = str(request.headers.get("authorization") or "")
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not token or token != token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "BEARER_TOKEN_REQUIRED", "message": "Authorization: Bearer token is required"},
        )
    return token


async def _bounded_json_body(request: Request) -> dict[str, Any]:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_PUSH_BODY_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail={"code": "PUSH_BODY_TOO_LARGE", "message": "Pub/Sub push body exceeds 256 KiB"},
                )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_CONTENT_LENGTH", "message": "Content-Length is invalid"},
            ) from exc
    body = await request.body()
    if len(body) > MAX_PUSH_BODY_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "PUSH_BODY_TOO_LARGE", "message": "Pub/Sub push body exceeds 256 KiB"},
        )
    if not body:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "EMPTY_PUSH_BODY", "message": "Pub/Sub push body is required"},
        )
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_PUSH_JSON", "message": "Pub/Sub push body must be valid JSON"},
        ) from exc
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_PUSH_JSON", "message": "Pub/Sub push body must be a JSON object"},
        )
    return payload


@router.post("/watch")
async def enable_gmail_watch(
    payload: GmailWatchEnableRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await get_gmail_watch_service().enable_watch(
            user_id=current_user.user_id,
            connector_instance_id=payload.connector_instance_id,
            topic_name=payload.topic_name,
            subscription_name=payload.subscription_name,
            audience=payload.audience,
            service_account_email=payload.service_account_email,
            ai_instance_id=payload.ai_instance_id,
            trigger_id=payload.trigger_id,
            recovery_query=payload.recovery_query,
            recovery_label_ids=payload.recovery_label_ids,
            watch_label_ids=payload.watch_label_ids,
            label_filter_behavior=payload.label_filter_behavior,
        )
    except GmailWatchServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/watch")
async def get_gmail_watch_status(
    connector_instance_id: UUID = Query(...),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await get_gmail_watch_service().get_watch_status(
            user_id=current_user.user_id,
            connector_instance_id=connector_instance_id,
        )
    except GmailWatchServiceError as exc:
        raise _http_error(exc) from exc


@router.delete("/watch")
async def disable_gmail_watch(
    connector_instance_id: UUID = Query(...),
    local_cleanup_confirmed: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await get_gmail_watch_service().disable_watch(
            user_id=current_user.user_id,
            connector_instance_id=connector_instance_id,
            local_cleanup_confirmed=local_cleanup_confirmed,
        )
    except GmailWatchServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/sync")
async def sync_gmail_history(
    payload: GmailWatchSyncRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await get_gmail_watch_service().sync_history(
            user_id=current_user.user_id,
            connector_instance_id=payload.connector_instance_id,
        )
    except GmailWatchServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/push/{connector_instance_id}")
async def receive_gmail_push(
    connector_instance_id: UUID,
    request: Request,
) -> dict[str, Any]:
    bearer_token = _bearer_token(request)
    envelope = await _bounded_json_body(request)
    try:
        result = await get_gmail_watch_service().process_push(
            connector_instance_id=connector_instance_id,
            bearer_token=bearer_token,
            envelope=envelope,
        )
    except GmailWatchServiceError as exc:
        raise _http_error(exc) from exc
    return {"received": True, **result}


__all__ = ["MAX_PUSH_BODY_BYTES", "router"]
