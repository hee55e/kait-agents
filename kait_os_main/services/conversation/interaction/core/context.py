from __future__ import annotations

import asyncio as _asyncio
import logging
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, status

from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.config import DEFAULT_CONFIG
from kait_os_main.core.execution.executor_config_access import get_executor_config_value
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import (
    build_request_message_preview,
    clear_request_manuals_snapshot,
    inject_custom_tools_or_raise,
    register_request_tracking,
    set_client_secrets_or_raise,
    should_skip_request_tracking,
)
from kait_os_main.services.conversation.session_seed_service import (
    SessionSeedResolutionError,
    get_session_seed_service,
)
from kait_os_main.services.conversation.user_identity import resolve_user_uuid

logger = logging.getLogger(__name__)


class ConversationContextMixin:
    @staticmethod
    def _resolve_user_uuid(user) -> UUID | None:
        return resolve_user_uuid(user)

    async def _get_executor_config(self):
        """Load executor_config once per service instance."""
        if self._executor_config_loaded:
            return self._executor_config
        self._executor_config_loaded = True

        if not self._user_uuid:
            return None

        try:
            from kait_os_main.crud.user import get_user_config

            if self.db is not None:
                self._executor_config = await get_user_config(self.db, self._user_uuid)
            elif self.unit_of_work is not None:
                async with self._require_unit_of_work().open("conversation.executor_config") as config_db:
                    self._executor_config = await get_user_config(config_db, self._user_uuid)
            else:
                self._executor_config = None
        except Exception as exc:
            logger.warning(f"[ConversationService] Failed to load executor_config: {exc}")
            self._executor_config = None

        return self._executor_config

    async def _get_message_preview_length(self) -> int:
        """Resolve message preview length from executor_config with fallback."""
        executor_config = await self._get_executor_config()
        length = get_executor_config_value(executor_config, "max_message_preview_length")
        if not isinstance(length, int) or length <= 0:
            length = DEFAULT_CONFIG.MAX_MESSAGE_PREVIEW_LENGTH
        return length

    async def _get_max_self_invokes(self) -> int:
        """Resolve AI-to-AI recursion cap from executor_config with fallback."""
        executor_config = await self._get_executor_config()
        max_self_invokes = get_executor_config_value(executor_config, "max_self_invokes")
        if not isinstance(max_self_invokes, int) or max_self_invokes <= 0:
            max_self_invokes = DEFAULT_CONFIG.MAX_SELF_INVOKES
        return max_self_invokes

    async def _resolve_personal_session_id(self, request: ConversationTurnRequest) -> UUID:
        """Resolve personal-session ID using backend seed contract."""
        if self._user_uuid is None:
            # Fallback for unexpected user context; preserve deprecated behavior.
            if request.session_id and request.session_seed and request.session_id != request.session_seed:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="session_id and session_seed must match when both are provided",
                )
            return request.session_id or request.session_seed or uuid4()

        try:
            return await get_session_seed_service().resolve_session_id(
                owner_id=self._user_uuid,
                session_id=request.session_id,
                session_seed=request.session_seed,
            )
        except SessionSeedResolutionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    async def _build_session_update_payload(self, session_id: UUID) -> dict[str, Any] | None:
        """Build the canonical session sync payload for SSE/global convergence."""
        from kait_os_main.services.conversation.flow import build_session_sync_payload

        return await build_session_sync_payload(self.db, session_id)

    @staticmethod
    def _annotate_session_update_payload(
        *,
        payload: dict[str, Any],
        request: ConversationTurnRequest,
    ) -> dict[str, Any]:
        """session_updated payload에 source/ai_instance_id를 보강한다."""
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        source = str(metadata.get("source") or "").strip().lower() or "chat"
        payload["source"] = source

        request_ai_instance_id = str(request.ai_instance_id)
        durable_ai_instance_id = str(payload.get("ai_instance_id") or "").strip()
        if durable_ai_instance_id:
            if durable_ai_instance_id != request_ai_instance_id:
                payload["caller_ai_id"] = request_ai_instance_id
        else:
            payload["ai_instance_id"] = request_ai_instance_id
        return payload

    async def _publish_session_updated_global(self, payload: dict[str, Any]) -> None:
        """사용자 전역 채널로 session_updated 이벤트 브로드캐스트."""
        if not payload or not self._user_id:
            return

        try:
            from kait_os_main.services.events.state_event_channel import get_state_event_channel

            session_updated_event = {"event": EventType.SESSION_UPDATED.value, "data": payload}
            await get_state_event_channel().publish(
                self._user_id,
                session_updated_event,
            )
        except Exception as e:
            if self.db is not None:
                try:
                    await self.db.rollback()
                except Exception as rollback_exc:
                    logger.debug(f"[ConversationService] rollback skipped after global session_updated publish failure: {rollback_exc}")
            logger.debug(f"[ConversationService] Global session_updated publish failed: {e}")
        finally:
            await self._relay_session_update_to_messenger(payload)

    async def _relay_session_update_to_messenger(self, payload: dict[str, Any]) -> None:
        """session_updated payload를 메신저 채널로 릴레이한다."""
        if not isinstance(payload, dict):
            return
        if not self._user_uuid:
            return

        source = str(payload.get("source") or "").strip().lower()
        if source == "messenger_bridge":
            return

        async def _relay(db) -> None:
            from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

            await get_messenger_handler().relay_session_update_to_connected_channels(
                db=db,
                owner_user_id=self._user_uuid,
                payload=payload,
            )

        try:
            if self.db is not None:
                await _relay(self.db)
            elif self.unit_of_work is not None:
                async with self._require_unit_of_work().open("conversation.session_relay") as relay_db:
                    await _relay(relay_db)
            else:
                return
        except Exception as exc:
            if self.db is not None:
                try:
                    await self.db.rollback()
                except Exception as rollback_exc:
                    logger.debug(f"[ConversationService] rollback skipped after messenger relay failure: {rollback_exc}")
            logger.debug("[ConversationService] Messenger relay skipped: %s", exc)

    async def _validate_ai_instance(self, ai_instance_id: UUID):
        """AI 인스턴스 검증"""
        ai_instance = await crud_cognitive_architecture.get_ai_instance(db=self.db, ai_instance_id=ai_instance_id)

        if not ai_instance:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="지정된 AI 인스턴스를 찾을 수 없습니다.")

        if self._user_uuid and ai_instance.user_id != self._user_uuid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="이 AI 인스턴스에 접근할 권한이 없습니다."
            )

        return ai_instance

    async def _init_request_tracking(self, request, ai_instance):
        """요청 추적 초기화 (월드 세션)"""
        if should_skip_request_tracking(
            world_session_id=request.world_session_id,
            metadata=request.metadata,
        ):
            return None

        preview_length = await self._get_message_preview_length()
        message_preview = build_request_message_preview(
            user_message=request.user_message,
            preview_length=preview_length,
        )
        return await register_request_tracking(
            world_session_id=request.world_session_id,
            ai_instance_id=request.ai_instance_id,
            ai_instance_name=ai_instance.name if ai_instance else "AI",
            user_uuid=self._user_uuid,
            message_preview=message_preview,
            current_task=_asyncio.current_task(),
        )

    async def _load_tools(self, request):
        """도구 로딩"""
        set_client_secrets_or_raise(client_secrets=request.client_secrets, log=logger)
        clear_request_manuals_snapshot()
        # User-tool and Skill catalog snapshots are intentionally not
        # materialized here. Request snapshots are execution-boundary handoff
        # payloads, not catalog authority. User tools are lazy-seeded only for
        # actually requested/bound allowed_tools; Skill binding is resolved after
        # graph load from execution-path ProcessorUnit.config['skills'] before
        # ContextBuilder consumes the request-scoped snapshot.

        # Custom tools 주입
        if request.custom_tools:
            inject_custom_tools_or_raise(custom_tools=request.custom_tools, log=logger)
            logger.info(f"✅ Injected {len(request.custom_tools)} custom tools")
