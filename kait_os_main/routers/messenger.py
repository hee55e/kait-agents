"""
Messenger Bridge Webhook Router

외부 메신저로부터 웹훅 요청을 수신하고 AI에게 전달합니다.

URL: POST /api/v1/messenger/{channel_id}
- 인증 없이 접근 가능
- 플랫폼별 서명 검증으로 보안
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler
from kait_os_main.services.connector_handlers.messenger_handler_parts.flows.inbound import (
    require_channel_ai_ownership,
    verify_channel_webhook_signature,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Messenger Bridge"])

_messenger_background_tasks: set[asyncio.Task[None]] = set()


_CALLBACK_PARTIAL_PREFIX = "시간 제한으로 완료 전까지 확인된 내용만 먼저 답합니다."
_CALLBACK_PARTIAL_SUFFIX = (
    '[일부 응답] 이번 작업은 여기서 종료되었으며 자동으로 이어서 전송되지 않습니다. '
    '계속하려면 “계속”이라고 보내 주세요.'
)
_CALLBACK_TIMEOUT_MESSAGE = (
    "요청을 이번 응답의 처리 시간 안에 완료하지 못했습니다. "
    "이 작업은 백그라운드에서 계속되지 않으며, 완료 후 자동으로 전송되는 메시지도 없습니다. "
    "범위를 줄여 다시 요청해 주세요."
)
_CALLBACK_FAILED_MESSAGE = (
    "요청을 처리하지 못했습니다. 이번 작업은 종료되었으며 자동 재시도되거나 나중에 전송되지 않습니다. "
    "잠시 후 다시 요청해 주세요."
)


class MessengerWebhookResponse(BaseModel):
    """웹훅 응답"""
    status: str
    message: str | None = None
    response_text: str | None = None


@dataclass
class MessengerWebhookProcessingResult:
    """AI processing result plus an optional provider-native webhook body."""

    response_text: str = ""
    response_attachments: list[dict[str, Any]] = field(default_factory=list)
    direct_response_body: object | None = None


# ========================================
# Webhook Endpoint (Public - No Auth)
# ========================================

@router.post("/{channel_id}")
async def receive_messenger_webhook(
    channel_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    외부 메신저로부터 웹훅 수신

    인증 없이 접근 가능 - 서명 검증으로 보안

    Args:
        channel_id: 채널 UUID
        request: HTTP 요청

    Returns:
        플랫폼에 맞는 응답
    """
    handler = get_messenger_handler()
    webhook_received_monotonic = monotonic()

    # 1. 채널 조회
    channel = await handler.get_channel_by_uuid(db, channel_id)
    if not channel:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Channel not found",
        )

    # 채널 상태 확인
    if channel.status not in ("connected", "active"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Channel is not active: {channel.status}",
        )

    config = channel.config or {}
    platform = config.get("platform")
    if not platform:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Channel platform not configured",
        )

    # 2. 어댑터 로드
    try:
        adapter = handler._get_adapter(platform)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )

    # 3. 요청 데이터 읽기
    try:
        request_body = await request.body()
        if request_body:
            import json
            request_data = json.loads(request_body)
        else:
            request_data = {}
    except Exception as e:
        logger.warning(f"Failed to parse request body: {e}")
        request_data = {}

    # 헤더를 딕셔너리로 변환
    headers = dict(request.headers)

    # 4. 서명 및 채널 AI 소유권 검증
    credentials = handler.get_decrypted_credentials(channel)
    try:
        credentials = await verify_channel_webhook_signature(
            adapter=adapter,
            connector=channel,
            request_body=request_body,
            headers=headers,
            credentials=credentials,
        )
        await require_channel_ai_ownership(db, channel)
    except ValueError as exc:
        logger.warning("Rejected messenger webhook for channel %s: %s", channel_id, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid channel authority or signature",
        ) from exc

    # 5. 플랫폼별 웹훅 제어 응답(Handshake / Deferred ACK)
    dispatch_directive = await adapter.get_webhook_dispatch_directive(request_data, headers)

    # 6. 메시지 파싱. Deferred ACK는 최종 provider 응답을 약속하므로
    # paused/malformed 요청을 ACK만 하고 버리지 않도록 먼저 파싱한다.
    message = await adapter.parse_request(request_data, headers)
    should_process_message = bool(message)
    if dispatch_directive:
        should_process_message = bool(dispatch_directive.process_message and message)

    ingress_state = handler.get_effective_ingress_runtime_state_for_connector(channel)
    if bool(ingress_state.get("paused")):
        logger.warning(
            "Ignoring webhook while messenger ingress paused: channel_id=%s platform=%s scope=%s reason=%s",
            channel_id,
            platform,
            ingress_state.get("scope"),
            ingress_state.get("reason"),
        )
        if dispatch_directive and dispatch_directive.requires_deferred_completion:
            return _build_direct_processing_error_response(
                adapter,
                message,
                "현재 메시지 처리가 일시 중지되어 있습니다. 잠시 후 다시 시도해 주세요.",
            )
        if dispatch_directive and dispatch_directive.response_body is not None:
            return _build_dispatch_response(
                dispatch_directive.response_body,
                dispatch_directive.status_code,
                dispatch_directive.response_headers,
            )
        return {"status": "ignored", "reason": "ingress_paused"}

    if dispatch_directive and not should_process_message:
        if dispatch_directive.requires_deferred_completion:
            return _build_direct_processing_error_response(
                adapter,
                message,
                "요청 형식을 확인할 수 없습니다. 메시지를 다시 보내 주세요.",
            )
        return _build_dispatch_response(
            dispatch_directive.response_body,
            dispatch_directive.status_code,
            dispatch_directive.response_headers,
        )

    if not should_process_message:
        # 처리할 메시지 없음 (이벤트 유형이 다르거나 빈 메시지)
        if platform == "kakao_channel":
            return _build_direct_processing_error_response(
                adapter,
                message,
                "요청 형식을 확인할 수 없습니다. 메시지를 다시 보내 주세요.",
            )
        return {"status": "ok", "message": "No message to process"}

    if dispatch_directive and dispatch_directive.async_process_message:
        preclaimed_dedupe_key = None
        if dispatch_directive.requires_deferred_completion:
            if handler._is_duplicate_message(channel, message):
                return _build_direct_processing_error_response(
                    adapter,
                    message,
                    "이미 처리된 요청입니다.",
                )
            preclaimed_dedupe_key = handler._extract_message_dedupe_key(message)
            if preclaimed_dedupe_key and not await handler._acquire_inflight_dedupe_key(
                preclaimed_dedupe_key
            ):
                return _build_direct_processing_error_response(
                    adapter,
                    message,
                    "이미 처리 중인 요청입니다.",
                )
            if preclaimed_dedupe_key and handler._is_duplicate_message(channel, message):
                await handler._release_inflight_dedupe_key(preclaimed_dedupe_key)
                return _build_direct_processing_error_response(
                    adapter,
                    message,
                    "이미 처리된 요청입니다.",
                )
            _initialize_provider_callback_deadline(
                adapter,
                message,
                received_at_monotonic=webhook_received_monotonic,
            )
        try:
            _spawn_message_ai_background(
                channel_id=channel_id,
                message=message,
                preclaimed_dedupe_key=preclaimed_dedupe_key,
            )
        except Exception:
            if preclaimed_dedupe_key:
                await handler._release_inflight_dedupe_key(preclaimed_dedupe_key)
            logger.exception("Failed to schedule messenger background processing")
            return _build_direct_processing_error_response(
                adapter,
                message,
                "요청 처리를 시작하지 못했습니다. 잠시 후 다시 시도해 주세요.",
            )
        return _build_dispatch_response(
            dispatch_directive.response_body,
            dispatch_directive.status_code,
            dispatch_directive.response_headers,
        )

    # 7. AI 호출
    try:
        ai_response = await _process_message_with_ai(
            db=db,
            channel=channel,
            config=config,
            message=message,
            credentials=credentials,
            adapter=adapter,
        )
    except Exception as e:
        logger.error(f"AI processing error: {e}", exc_info=True)
        if adapter.replies_via_webhook_response():
            error_body = adapter.build_direct_webhook_response(
                message,
                "요청 처리 중 오류가 발생했습니다.",
                [],
            )
            if error_body is not None:
                return _build_dispatch_response(error_body)
        # 에러 시에도 200 반환 (웹훅 재시도 방지)
        return {"status": "error", "message": str(e)}

    # 8. 응답
    if dispatch_directive and dispatch_directive.response_body is not None:
        return _build_dispatch_response(
            dispatch_directive.response_body,
            dispatch_directive.status_code,
            dispatch_directive.response_headers,
        )

    if isinstance(ai_response, MessengerWebhookProcessingResult):
        if ai_response.direct_response_body is not None:
            return _build_dispatch_response(ai_response.direct_response_body)
        response_text = ai_response.response_text
    else:
        # Compatibility for narrow tests and older internal callers.
        response_text = str(ai_response or "")

    if platform == "custom":
        # Custom 웹훅은 응답을 직접 반환
        return {
            "status": "ok",
            "response": response_text,
        }
    # Telegram/Slack/Discord는 별도 API로 응답 전송
    return {"status": "ok"}


def _build_dispatch_response(
    body: Any,
    status_code: int = status.HTTP_200_OK,
    headers: dict[str, str] | None = None,
) -> Response:
    response_headers = headers or {}
    if body is None:
        return Response(status_code=status_code, headers=response_headers)
    if isinstance(body, (dict, list)):
        return JSONResponse(content=body, status_code=status_code, headers=response_headers)
    if isinstance(body, bytes):
        return Response(content=body, status_code=status_code, headers=response_headers)
    return Response(content=str(body), status_code=status_code, headers=response_headers)


def _build_direct_processing_error_response(
    adapter: Any,
    message: Any,
    response_text: str,
) -> Response | dict[str, str]:
    if adapter.replies_via_webhook_response():
        body = adapter.build_direct_webhook_response(message, response_text, [])
        if body is not None:
            return _build_dispatch_response(body)
    return {"status": "error", "message": response_text}


def _initialize_provider_callback_deadline(
    adapter: Any,
    message: Any,
    *,
    received_at_monotonic: float,
) -> None:
    response_context = getattr(message, "response_context", None)
    if not isinstance(response_context, dict):
        response_context = {}
        message.response_context = response_context
    total_timeout = 55.0
    timeout_accessor = getattr(adapter, "callback_total_timeout_seconds", None)
    if callable(timeout_accessor):
        configured = timeout_accessor()
        if isinstance(configured, (int, float)) and configured > 0:
            total_timeout = float(configured)
    response_context["callback_deadline_monotonic"] = received_at_monotonic + total_timeout


def _provider_callback_processing_budget(adapter: Any, message: Any) -> float:
    response_context = getattr(message, "response_context", None)
    deadline = response_context.get("callback_deadline_monotonic") if isinstance(response_context, dict) else None
    if not isinstance(deadline, (int, float)):
        return 0.0

    processing_cap = 48.0
    processing_accessor = getattr(adapter, "callback_processing_timeout_seconds", None)
    if callable(processing_accessor):
        configured = processing_accessor()
        if isinstance(configured, (int, float)) and configured > 0:
            processing_cap = float(configured)

    delivery_reserve = 5.0
    delivery_accessor = getattr(adapter, "callback_delivery_timeout_seconds", None)
    if callable(delivery_accessor):
        configured = delivery_accessor()
        if isinstance(configured, (int, float)) and configured > 0:
            delivery_reserve = float(configured)

    remaining = float(deadline) - monotonic()
    return min(processing_cap, max(0.0, remaining - delivery_reserve))


def _build_provider_callback_delivery_contract(
    adapter: Any,
    *,
    effective_processing_budget_seconds: float,
) -> dict[str, Any] | None:
    accessor = getattr(adapter, "callback_delivery_contract", None)
    if not callable(accessor):
        return None
    contract = accessor(
        effective_processing_budget_seconds=effective_processing_budget_seconds,
    )
    return dict(contract) if isinstance(contract, dict) else None


def _bounded_partial_callback_text(adapter: Any, body: str) -> str:
    normalized_body = str(body or "").strip()
    prefix = _CALLBACK_PARTIAL_PREFIX
    suffix = _CALLBACK_PARTIAL_SUFFIX
    separator = "\n\n"
    max_length_accessor = getattr(adapter, "max_text_length", None)
    max_length = max_length_accessor() if callable(max_length_accessor) else None
    if isinstance(max_length, int) and max_length > 0:
        fixed_length = len(prefix) + len(suffix) + (len(separator) * 2)
        body_budget = max(max_length - fixed_length, 0)
        if len(normalized_body) > body_budget:
            if body_budget <= 1:
                normalized_body = ""
            else:
                normalized_body = normalized_body[: body_budget - 1].rstrip() + "…"
    parts = [prefix]
    if normalized_body:
        parts.append(normalized_body)
    parts.append(suffix)
    return separator.join(parts)


def _format_provider_callback_outcome(
    adapter: Any,
    *,
    text: str,
    attachments: list[dict[str, Any]],
    outcome: str,
    terminal: bool,
    continuation_available: bool,
) -> tuple[str, list[dict[str, Any]]]:
    normalized_outcome = str(outcome or "complete").strip().lower()
    if not terminal or continuation_available:
        return _CALLBACK_TIMEOUT_MESSAGE, []
    if normalized_outcome == "partial":
        if not str(text or "").strip() and not attachments:
            return _CALLBACK_TIMEOUT_MESSAGE, []
        return _bounded_partial_callback_text(adapter, text), attachments
    if normalized_outcome == "timeout":
        return _CALLBACK_TIMEOUT_MESSAGE, []
    if normalized_outcome == "failed":
        return _CALLBACK_FAILED_MESSAGE, []
    if normalized_outcome != "complete":
        return _CALLBACK_FAILED_MESSAGE, []
    if not str(text or "").strip() and not attachments:
        return _CALLBACK_FAILED_MESSAGE, []
    return str(text or ""), attachments


def _spawn_message_ai_background(
    *,
    channel_id: str,
    message: Any,
    preclaimed_dedupe_key: str | None = None,
) -> None:
    task = asyncio.create_task(
        _process_message_with_ai_background(
            channel_id=channel_id,
            message=message,
            preclaimed_dedupe_key=preclaimed_dedupe_key,
        )
    )
    _messenger_background_tasks.add(task)
    task.add_done_callback(_messenger_background_tasks.discard)


async def _process_message_with_ai_background(
    channel_id: str,
    message: Any,
    preclaimed_dedupe_key: str | None = None,
) -> None:
    """
    3초 ACK 요구 플랫폼(예: Slack/Discord)을 위해 백그라운드에서 AI 처리.
    """
    from kait_os_main.db_models.database import AsyncSessionLocal

    handler = None
    try:
        handler = get_messenger_handler()
        async with AsyncSessionLocal() as db:
            channel = await handler.get_channel_by_uuid(db, channel_id)
            if not channel:
                raise LookupError(f"Background webhook channel not found: {channel_id}")

            await require_channel_ai_ownership(db, channel)
            config = channel.config or {}
            platform = config.get("platform")
            if not platform:
                raise ValueError(f"Background webhook platform missing: {channel_id}")

            adapter = handler._get_adapter(platform)
            credentials = handler.get_decrypted_credentials(channel)
            await _process_message_with_ai(
                db=db,
                channel=channel,
                config=config,
                message=message,
                credentials=credentials,
                adapter=adapter,
                force_outbound_response=_message_uses_provider_callback(message),
                preclaimed_dedupe_key=preclaimed_dedupe_key,
            )
            await db.commit()
    except Exception:
        logger.exception("Background webhook processing failed for channel=%s", channel_id)
        if (
            _message_uses_provider_callback(message)
            and not _provider_callback_delivery_attempted(message)
        ):
            await _send_provider_callback_error_best_effort(message)
    finally:
        if preclaimed_dedupe_key and handler is not None:
            await handler._release_inflight_dedupe_key(preclaimed_dedupe_key)


async def _process_message_with_ai(
    db: AsyncSession,
    channel,
    config: dict[str, Any],
    message,
    credentials: dict[str, str],
    adapter,
    force_outbound_response: bool = False,
    preclaimed_dedupe_key: str | None = None,
) -> MessengerWebhookProcessingResult:
    """
    AI로 메시지 처리하고 응답 전송

    Args:
        db: DB 세션
        channel: 채널 레코드
        config: 채널 설정
        message: 파싱된 메시지
        credentials: 인증 정보
        adapter: 플랫폼 어댑터

    Returns:
        응답 텍스트/첨부와 선택적 provider-native HTTP body
    """
    from uuid import UUID as UUIDType

    from kait_os_main.services.conversation.external import process_external_message

    handler = get_messenger_handler()
    ingress_state = handler.get_effective_ingress_runtime_state_for_connector(channel)
    await require_channel_ai_ownership(db, channel)
    if bool(ingress_state.get("paused")):
        logger.warning(
            "Skipping webhook message while messenger ingress paused: platform=%s chat_id=%s message_id=%s scope=%s reason=%s",
            message.platform,
            getattr(message, "chat_id", None),
            getattr(message, "message_id", None),
            ingress_state.get("scope"),
            ingress_state.get("reason"),
        )
        if force_outbound_response:
            await handler._send_processed_response(
                adapter,
                credentials,
                message,
                "현재 메시지 처리가 일시 중지되어 있습니다. 잠시 후 다시 시도해 주세요.",
                [],
            )
            if _provider_callback_delivery_attempted(message):
                handler._record_message_processed(channel, message)
                try:
                    await db.commit()
                except Exception as exc:
                    logger.warning("Failed to persist paused callback attempt dedupe state: %s", exc)
        return _build_skipped_processing_result(adapter, message)

    if handler._should_skip_discord_admission(message, credentials):
        return _build_skipped_processing_result(adapter, message)

    # AI Instance ID
    ai_instance_id = config.get("ai_instance_id")
    if not ai_instance_id:
        raise ValueError("AI Instance not configured for this channel")

    if handler._is_duplicate_message(channel, message):
        logger.info(
            "Skipping duplicate webhook message: platform=%s chat_id=%s message_id=%s",
            message.platform,
            getattr(message, "chat_id", None),
            getattr(message, "message_id", None),
        )
        return _build_skipped_processing_result(adapter, message)

    if handler._is_bot_origin_message(message):
        logger.info(
            "Skipping bot-origin webhook message: platform=%s chat_id=%s message_id=%s",
            message.platform,
            getattr(message, "chat_id", None),
            getattr(message, "message_id", None),
        )
        return _build_skipped_processing_result(adapter, message)

    dedupe_key = handler._extract_message_dedupe_key(message)
    if preclaimed_dedupe_key and preclaimed_dedupe_key != dedupe_key:
        raise ValueError("Preclaimed messenger dedupe key does not match parsed message")
    if dedupe_key and not preclaimed_dedupe_key:
        if not await handler._acquire_inflight_dedupe_key(dedupe_key):
            logger.info(
                "Skipping inflight duplicate webhook message: platform=%s chat_id=%s message_id=%s dedupe_key=%s",
                message.platform,
                getattr(message, "chat_id", None),
                getattr(message, "message_id", None),
                dedupe_key,
            )
            return _build_skipped_processing_result(adapter, message)

    # 세션 ID 구성 (플랫폼:채널:채팅방[:스레드])
    session_key, session_id_override = await handler.resolve_inbound_session_context(
        db=db,
        connector=channel,
        message=message,
        ai_instance_id=str(ai_instance_id),
    )
    direct_response = bool(adapter.replies_via_webhook_response()) and not force_outbound_response
    stream_state: dict[str, Any] = {}
    stream_callback = None
    if (
        not direct_response
        and not force_outbound_response
        and getattr(adapter, "platform", None) != "custom"
    ):
        stream_callback = handler.create_tool_progress_callback(
            adapter=adapter,
            credentials=credentials,
            message=message,
            state=stream_state,
        )
    typing_task = None
    if not direct_response and not force_outbound_response:
        typing_task = handler._start_typing_pulse_if_supported(
            adapter=adapter,
            credentials=credentials,
            message=message,
            stream_state=stream_state,
        )
    ai_user_message, ai_attachments = await adapter.build_ai_input(credentials, message)

    # AI 호출 (conversation.external 처리 경로 사용)
    response_text = ""
    response_attachments: list[dict[str, Any]] = []
    response_outcome = "complete"
    response_terminal = True
    response_continuation_available = False
    resolved_session_id = session_id_override
    try:
        try:
            # Finish inbound/channel preflight before the provider stream starts.
            # The same session can be reused after the stream without retaining
            # a checkout or transaction during the remote wait.
            await db.commit()
            timeout_seconds = None
            if direct_response:
                timeout_seconds = adapter.direct_webhook_timeout_seconds()
            elif force_outbound_response:
                timeout_seconds = _provider_callback_processing_budget(adapter, message)
                if timeout_seconds <= 0:
                    raise TimeoutError("Provider callback processing deadline exhausted")

            messenger_delivery_contract = None
            if force_outbound_response and isinstance(timeout_seconds, (int, float)):
                messenger_delivery_contract = _build_provider_callback_delivery_contract(
                    adapter,
                    effective_processing_budget_seconds=float(timeout_seconds),
                )

            process_coro = process_external_message(
                db=db,
                ai_instance_id=UUIDType(ai_instance_id),
                user_message=ai_user_message,
                session_key=session_key,
                connector_instance_id=UUIDType(str(channel.connector_instance_id)),
                session_type=config.get("session_type", "personal"),
                session_id_override=session_id_override,
                metadata=handler._build_external_metadata(channel, message, ai_attachments),
                attachments=ai_attachments,
                messenger_delivery_contract=messenger_delivery_contract,
                on_stream_event=stream_callback,
                return_result=True,
            )
            if isinstance(timeout_seconds, (int, float)) and timeout_seconds > 0:
                response_result = await asyncio.wait_for(process_coro, timeout=float(timeout_seconds))
            else:
                response_result = await process_coro
            response_text, response_attachments, resolved_session_id = handler._extract_external_response_payload(
                response_result
            )

            response_outcome = str(getattr(response_result, "outcome", "complete") or "complete")
            response_terminal = bool(getattr(response_result, "terminal", True))
            response_continuation_available = bool(
                getattr(response_result, "continuation_available", False)
            )
            if force_outbound_response:
                response_text, response_attachments = _format_provider_callback_outcome(
                    adapter,
                    text=response_text,
                    attachments=response_attachments,
                    outcome=response_outcome,
                    terminal=response_terminal,
                    continuation_available=response_continuation_available,
                )
        except TimeoutError:
            logger.error(
                "External processor timed out for platform=%s callback=%s",
                getattr(adapter, "platform", None),
                force_outbound_response,
            )
            response_outcome = "timeout"
            if force_outbound_response:
                response_text = _CALLBACK_TIMEOUT_MESSAGE
                response_attachments = []
            else:
                response_text = "[오류] 응답 생성 시간이 초과되었습니다."
        except Exception as e:
            logger.error(
                "External processor failed for platform=%s error_type=%s",
                getattr(adapter, "platform", None),
                type(e).__name__,
                exc_info=True,
            )
            if force_outbound_response:
                response_outcome = "failed"
                response_text = _CALLBACK_FAILED_MESSAGE
                response_attachments = []
            else:
                response_text = f"[오류] {str(e)}"
        finally:
            await handler.finalize_tool_progress_callback(stream_state)
            await handler._stop_typing_pulse(
                typing_task=typing_task,
                stream_state=stream_state,
            )

        streamed_text_count = int(stream_state.get("streamed_text_count", 0) or 0)
        should_suppress_final_text = (
            not direct_response
            and not force_outbound_response
            and streamed_text_count > 0
            and not str(response_text).startswith("[오류]")
        )
        if should_suppress_final_text:
            response_text = ""
        if not str(response_text or "").strip():
            response_text = ""
        if force_outbound_response and not response_text and not response_attachments:
            response_outcome = "failed"
            response_text = _CALLBACK_FAILED_MESSAGE

        direct_response_body = None
        if direct_response:
            direct_response_body = adapter.build_direct_webhook_response(
                message,
                response_text,
                response_attachments,
            )
            if direct_response_body is None:
                return MessengerWebhookProcessingResult(
                    response_text=response_text,
                    response_attachments=response_attachments,
                )
        else:
            send_succeeded = await handler._send_processed_response(
                adapter,
                credentials,
                message,
                response_text,
                response_attachments,
            )
            if not send_succeeded:
                if force_outbound_response and _provider_callback_delivery_attempted(message):
                    # Callback URLs are one-shot. Persist at-most-once state even when
                    # the provider response is lost or reports failure; durable retry
                    # requires a separately designed encrypted outbox.
                    handler._record_message_processed(
                        channel,
                        message,
                        session_id=resolved_session_id,
                    )
                    try:
                        await db.commit()
                    except Exception as exc:
                        logger.warning("Failed to persist callback attempt dedupe state: %s", exc)
                return MessengerWebhookProcessingResult(
                    response_text=response_text,
                    response_attachments=response_attachments,
                )

        handler._record_message_processed(
            channel,
            message,
            session_id=resolved_session_id,
        )
        try:
            await db.commit()
        except Exception as exc:
            logger.warning("Failed to persist webhook dedupe state: %s", exc)
    finally:
        if dedupe_key and not preclaimed_dedupe_key:
            await handler._release_inflight_dedupe_key(dedupe_key)

    return MessengerWebhookProcessingResult(
        response_text=response_text,
        response_attachments=response_attachments,
        direct_response_body=direct_response_body,
    )


async def _send_provider_callback_error_best_effort(message: Any) -> None:
    """Close an already-ACKed callback request after background preflight failure."""
    try:
        handler = get_messenger_handler()
        platform = str(getattr(message, "platform", "") or "").strip()
        if not platform:
            return
        adapter = handler._get_adapter(platform)
        sent = await handler._send_processed_response(
            adapter,
            {},
            message,
            _CALLBACK_FAILED_MESSAGE,
            [],
        )
        if not sent:
            logger.error("Best-effort provider callback error delivery failed: platform=%s", platform)
    except Exception:
        logger.exception("Best-effort provider callback error delivery raised unexpectedly")


def _provider_callback_delivery_attempted(message: Any) -> bool:
    response_context = getattr(message, "response_context", None)
    return bool(
        isinstance(response_context, dict)
        and response_context.get("callback_delivery_attempted") is True
    )


def _message_uses_provider_callback(message: Any) -> bool:
    response_context = getattr(message, "response_context", None)
    if not isinstance(response_context, dict):
        return False
    callback_url = response_context.get("callback_url")
    return isinstance(callback_url, str) and bool(callback_url.strip())


def _build_skipped_processing_result(adapter: Any, message: Any) -> MessengerWebhookProcessingResult:
    direct_body = None
    if adapter.replies_via_webhook_response():
        direct_body = adapter.build_direct_webhook_response(message, "", [])
    return MessengerWebhookProcessingResult(direct_response_body=direct_body)


# ========================================
# 헬스체크 (Telegram은 이걸로 URL 검증)
# ========================================

@router.get("/{channel_id}")
async def messenger_webhook_health(channel_id: str):
    """웹훅 URL 헬스체크 (GET 요청)"""
    return {"status": "ok", "channel_id": channel_id}
