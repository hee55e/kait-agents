from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.core.common.metadata_persistence import strip_parsed_attachment_metadata
from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.core.execution.executor_config_access import get_executor_config_value
from kait_os_main.core.sessions import BaseSession
from kait_os_main.core.sessions.factory import SessionFactory
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.sessions.personal import (
    build_final_user_message_for_personal_session as _build_final_user_message_for_personal_session_impl,
)
from kait_os_main.services.conversation.sessions.personal import (
    persist_or_update_personal_user_message as _persist_or_update_personal_user_message_impl,
)
from kait_os_main.services.conversation.sessions.personal import (
    persist_turn_start_for_personal_session as _persist_turn_start_for_personal_session_impl,
)
from kait_os_main.services.conversation.sessions.personal import (
    should_skip_turn_start as _should_skip_turn_start_impl,
)
from kait_os_main.services.conversation.sessions.personal import (
    upsert_personal_session_metadata as _upsert_personal_session_metadata_impl,
)
from kait_os_main.services.conversation.sessions.world.response_flow import (
    handle_world_session_response as _handle_world_session_response_impl,
)
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)


def _clone_owner_input_attestation(
    turn_start_receipt: dict[str, Any],
) -> dict[str, Any] | None:
    attestation = turn_start_receipt.get("owner_input_attestation")
    cloned = clone_json_value(attestation) if isinstance(attestation, dict) else None
    return cloned if isinstance(cloned, dict) else None


def _mark_turn_start_admission_failed_if_needed(exc: Exception) -> None:
    from kait_os_main.core.execution.long_input_policy import LongInputPolicyError
    from kait_os_main.services.conversation.flow import mark_long_input_admission_failed
    from kait_os_main.services.conversation.long_input_assets import ConversationLongInputAssetError

    if isinstance(exc, (LongInputPolicyError, ConversationLongInputAssetError)):
        mark_long_input_admission_failed(exc)


class ConversationPersistenceSessionOpsMixin:
    async def _handle_world_session_response(
        self,
        *,
        request,
        ai_instance,
        ai_instance_name: str,
        full_ai_response: UniversalContent,
        processing_time_ms: int,
        response_metadata: dict[str, Any],
    ) -> None:
        world_started = time.perf_counter()
        from kait_os_main.services.conversation.ai_interaction import AIInteractionService
        from kait_os_main.services.conversation.message_persistence import MessagePersistenceService

        if self.db is None:
            raise RuntimeError("World terminal persistence requires a phase-scoped DB session")
        await _handle_world_session_response_impl(
            request=request, ai_instance=ai_instance, ai_instance_name=ai_instance_name,
            full_ai_response=full_ai_response, processing_time_ms=processing_time_ms,
            response_metadata=response_metadata, ai_interaction=AIInteractionService(self.db),
            message_persistence=MessagePersistenceService(self.db, user_id=self._user_uuid),
            trigger_ai_response=self._trigger_ai_response, log=logger,
        )
        logger.info("[ConversationService] _handle_world_session_response duration_ms=%d", int((time.perf_counter() - world_started) * 1000))

    async def _upsert_personal_session_metadata(
        self, *, personal_session: BaseSession, request: ConversationTurnRequest
    ) -> None:
        await _upsert_personal_session_metadata_impl(personal_session=personal_session, request=request)

    async def _build_final_user_message_for_personal_session(
        self, *, request: ConversationTurnRequest, pipeline_state: dict[str, Any] | None
    ) -> tuple[UniversalContent, dict[str, Any] | None]:
        executor_config = await self._get_executor_config()
        return _build_final_user_message_for_personal_session_impl(
            request=request, pipeline_state=pipeline_state,
            save_parsed_enabled=bool(get_executor_config_value(executor_config, "save_parsed_to_history")),
            log=logger,
        )

    async def _persist_or_update_personal_user_message(
        self, *, repo: MessageRepository, request: ConversationTurnRequest, session_id: UUID,
        final_user_message: UniversalContent, final_user_metadata: dict[str, Any] | None,
        has_terminal_processors: bool,
    ) -> UUID | None:
        return await _persist_or_update_personal_user_message_impl(
            repo=repo, request=request, session_id=session_id, final_user_message=final_user_message,
            final_user_metadata=final_user_metadata, has_terminal_processors=has_terminal_processors,
            pending_user_message=self._pending_user_message, user_uuid=self._user_uuid,
            strip_parsed_attachment_metadata=strip_parsed_attachment_metadata, log=logger,
        )

    async def _persist_personal_response_with_retry(
        self, *, persist_once: Callable[[], Awaitable[UUID | None]], session_id: UUID, ai_instance_id: UUID
    ) -> tuple[UUID | None, Exception | None]:
        try:
            return await persist_once(), None
        except Exception as exc:
            if not is_failed_transaction_error(exc):
                return None, exc
            logger.warning("[ConversationService] Recovering invalid DB transaction before personal persistence retry: session=%s, ai=%s, error=%s", session_id, ai_instance_id, exc)
            try:
                await self.db.rollback()
            except Exception as rollback_exc:
                logger.debug("[ConversationService] rollback before personal persistence retry skipped: %s", rollback_exc)
                return None, exc
            try:
                return await persist_once(), None
            except Exception as retry_exc:
                logger.warning("[ConversationService] personal persistence retry failed after rollback: session=%s, ai=%s, error=%s", session_id, ai_instance_id, retry_exc)
                return None, retry_exc

    async def _persist_turn_start(
        self,
        request: ConversationTurnRequest,
        session_id: UUID,
        ai_instance,
        execution_id: str | None = None,
    ) -> ConversationTurnRequest:
        from kait_os_main.core.execution.browser_auth_wait import BROWSER_AUTH_RESUME_KEY

        resume = (request.metadata or {}).get(BROWSER_AUTH_RESUME_KEY)
        if resume is not None:
            from kait_os_main.services.execution.browser_auth_wait import load_browser_auth_resume
            from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork

            # A verified link resumes the source turn; it does not create a blank
            # human message or advance Owner-input provenance on the successor.
            await load_browser_auth_resume(
                locator=resume, execution_id=execution_id, turn_id=self._current_turn_id,
                unit_of_work=SQLAlchemyOrchestrationUnitOfWork(),
                expected_scope=(str(self._user_uuid), str(session_id), str(request.ai_instance_id)),
            )
            return request
        if _should_skip_turn_start_impl(request=request, user_uuid=self._user_uuid):
            return request
        try:
            make_default_session_name = None
            try:
                from kait_os_main.core.sessions import PersonalSession
                make_default_session_name = PersonalSession.make_default_session_name
            except Exception as ex:
                logger.debug(f"[ConversationService] Failed to import PersonalSession default namer: {ex}")
            turn_start_receipt = await _persist_turn_start_for_personal_session_impl(
                request=request, session_id=session_id, user_uuid=self._user_uuid, ai_instance=ai_instance,
                db=self.db, get_personal_session=self._get_personal_session,
                strip_parsed_attachment_metadata=strip_parsed_attachment_metadata, execution_id=execution_id,
                turn_id=self._current_turn_id,
                executor_config=await self._get_executor_config(),
                make_default_session_name=make_default_session_name, log=logger,
                owner_input_admission=getattr(self, "_owner_input_admission", None),
            )
            self._pending_user_message = {
                key: value
                for key, value in turn_start_receipt.items()
                if key != "canonical_request"
            }
            self._finalized_owner_input_boundary = _clone_owner_input_attestation(turn_start_receipt)
            canonical_request = turn_start_receipt.get("canonical_request")
            return canonical_request if isinstance(canonical_request, ConversationTurnRequest) else request
        except Exception as exc:
            await self.db.rollback()
            logger.error(f"[ConversationService] ❌ CRITICAL: Failed to persist turn start (session={session_id}): {exc}", exc_info=True)
            _mark_turn_start_admission_failed_if_needed(exc)
            raise RuntimeError(f"Failed to persist session state: {exc}") from exc

    async def _get_personal_session(self, session_id: UUID) -> BaseSession:
        if self.db is None:
            raise RuntimeError("Personal session access requires a phase-scoped DB session")
        return SessionFactory.create_session(
            session_type="personal", session_id=session_id, db=self.db, owner_id=self._user_uuid
        )
