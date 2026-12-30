"""
State Events Router - 글로벌 상태 동기화 SSE 엔드포인트

Organic Sync 시스템의 핵심 컴포넌트.
실행 세션과 무관하게 사용자별로 모든 상태 변경 이벤트를 수신합니다.

Usage:
    // Frontend (App.jsx)
    const eventSource = new EventSource('/api/state-events?token=...')
    eventSource.onmessage = (e) => {
        const data = JSON.parse(e.data)
        eventBus.processSSEEvent(data)
    }

Events:
    - file_created, file_updated, file_deleted
    - asset_created, asset_deleted, image_saved
    - tool_created, tool_updated, tool_deleted
    - tool_template_created, tool_template_updated, tool_template_deleted
    - processor_created, processor_updated
    - ai_instance_created, ai_instance_updated
    - graph_node_added, graph_node_updated, graph_node_removed
    - heartbeat (30초마다)
"""

import json
import logging
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from kait_os_main.db_models.user import User
from kait_os_main.services.events.state_event_channel import (
    build_state_event_scope_key,
    get_state_event_channel,
)
from kait_os_main.services.execution.session_runtime_state_events import (
    list_session_runtime_state_snapshot_payloads,
)
from kait_os_main.services.system.authn import get_current_active_user, get_current_active_user_sse

logger = logging.getLogger(__name__)
router = APIRouter()


def _resolve_owner_scope(owner_profile_id: str | None, owner_id: str | None) -> str | None:
    for candidate in (owner_id, owner_profile_id):
        if not isinstance(candidate, str):
            continue
        normalized = candidate.strip()
        if normalized:
            return normalized
    return None


class _DisconnectAwareStreamingResponse(StreamingResponse):
    """Close the body iterator immediately when ASGI reports client disconnect."""

    async def listen_for_disconnect(self, receive) -> None:
        await super().listen_for_disconnect(receive)
        close_body = getattr(self.body_iterator, "aclose", None)
        if callable(close_body):
            try:
                await close_body()
            except Exception as close_exc:
                logger.debug("State events body iterator close failed after disconnect: %s", close_exc)

    async def stream_response(self, send) -> None:
        try:
            await super().stream_response(send)
        finally:
            close_body = getattr(self.body_iterator, "aclose", None)
            if callable(close_body):
                try:
                    await close_body()
                except Exception as close_exc:
                    logger.debug("State events body iterator close failed after stream exit: %s", close_exc)


@router.get("/state-events")
async def subscribe_state_events(
    request: Request,
    owner_profile_id: str | None = Query(None, description="Owner profile scope (legacy alias)"),
    owner_id: str | None = Query(None, description="Owner profile scope for isolated viewport channels"),
    current_user: User = Depends(get_current_active_user_sse),
):
    """
    글로벌 상태 변경 SSE 엔드포인트.

    실행 세션과 무관하게 모든 상태 변경을 구독합니다.
    파일 생성, 에셋 저장, 도구 등록 등 모든 CRUD 이벤트를 실시간으로 수신합니다.

    Returns:
        SSE stream of state change events

    Events:
        - file_created: 파일 생성됨
        - file_updated: 파일 수정됨
        - file_deleted: 파일 삭제됨
        - asset_created: 에셋 생성됨
        - asset_deleted: 에셋 삭제됨
        - image_saved: 이미지 저장됨
        - tool_created: 도구 생성됨
        - tool_updated: 도구 수정됨
        - tool_deleted: 도구 삭제됨
        - tool_template_created: 도구 템플릿 생성됨
        - tool_template_updated: 도구 템플릿 수정됨
        - tool_template_deleted: 도구 템플릿 삭제됨
        - processor_created: 프로세서 생성됨
        - processor_updated: 프로세서 수정됨
        - graph_*: 그래프 변경 이벤트
        - heartbeat: 연결 유지용 (30초마다)
    """
    user_id = str(current_user.user_id)
    owner_scope = _resolve_owner_scope(owner_profile_id=owner_profile_id, owner_id=owner_id)
    scope_key = build_state_event_scope_key(user_id=user_id, owner_profile_id=owner_scope)
    channel = get_state_event_channel()

    async def event_generator() -> AsyncGenerator[str, None]:
        """SSE 이벤트 생성기 - subscribe-first snapshot + buffered delta drain."""
        subscription = None
        try:
            # Register before querying runtime snapshots. State updates published
            # during the DB query remain buffered in this subscription queue.
            subscription = await channel.open_scoped_subscription(
                user_id=user_id,
                owner_profile_id=owner_scope,
            )

            yield f"event: connected\ndata: {json.dumps({'user_id': user_id[:8], 'scope_key': scope_key, 'owner_id': owner_scope}, ensure_ascii=False)}\n\n"

            try:
                from kait_os_main.db_models.database import AsyncSessionLocal

                async with AsyncSessionLocal() as db:
                    runtime_snapshots = await list_session_runtime_state_snapshot_payloads(
                        db=db,
                        user_id=current_user.user_id,
                        owner_profile_id=owner_scope,
                    )
                for payload in runtime_snapshots:
                    yield f"event: state_update\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            except Exception as snapshot_exc:
                logger.debug("State events initial runtime snapshot failed: %s", snapshot_exc)

            async for event in subscription:
                event_type = event.get("event", "message")
                event_data = event.get("data", {})
                data_json = json.dumps(event_data, ensure_ascii=False)

                if event_type == "heartbeat":
                    logger.debug(f"Yielding SSE event: {event_type} - {data_json[:100]}...")
                else:
                    logger.info(f"Yielding SSE event: {event_type} - {data_json[:100]}...")
                yield f"event: {event_type}\ndata: {data_json}\n\n"
                if event_type in ("shutdown", "timeout"):
                    break

        except Exception as e:
            logger.error(f"State events stream error: {e}")
            yield f"event: error\ndata: {json.dumps({'message': str(e)})}\n\n"
        finally:
            close_subscription = getattr(subscription, "aclose", None)
            if callable(close_subscription):
                try:
                    await close_subscription()
                except Exception as close_exc:
                    logger.debug("State events subscription close failed: %s", close_exc)

    return _DisconnectAwareStreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # nginx 버퍼링 비활성화
        },
    )


@router.get("/state-events/status")
async def get_state_events_status(
    owner_profile_id: str | None = Query(None, description="Owner profile scope (legacy alias)"),
    owner_id: str | None = Query(None, description="Owner profile scope for isolated viewport channels"),
    current_user: User = Depends(get_current_active_user),
):
    """
    State Event Channel 상태 조회.

    Returns:
        현재 구독 상태 정보
    """
    user_id = str(current_user.user_id)
    owner_scope = _resolve_owner_scope(owner_profile_id=owner_profile_id, owner_id=owner_id)
    scope_key = build_state_event_scope_key(user_id=user_id, owner_profile_id=owner_scope)
    channel = get_state_event_channel()

    return {
        "user_id": user_id,
        "owner_id": owner_scope,
        "scope_key": scope_key,
        "subscriber_count": channel.get_scoped_subscriber_count(user_id=user_id, owner_profile_id=owner_scope),
        "total_subscribers": channel.get_total_subscriber_count(),
        "active_users": channel.get_active_user_count(),
    }
