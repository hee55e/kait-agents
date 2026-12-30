from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status

from kait_os_main.crud.chat import crud_chat_memory
from kait_os_main.core.execution.long_input_policy import LongInputHardCapExceeded
from kait_os_main.services.conversation.long_input_assets import (
    ConversationLongInputAssetError,
    ConversationLongInputIntegrityError,
    ConversationLongInputStorageVerificationError,
    ConversationLongInputUnavailableError,
)

from ..flows.session_sync import publish_session_sync_event


async def update_message(service, *, message_id: UUID, payload) -> dict:
    try:
        ok = await crud_chat_memory.update_message_content(service.db, message_id, service.user_id, payload.content)
        if not ok:
            raise HTTPException(status_code=404, detail="메시지를 찾을 수 없거나 권한이 없습니다.")
        await service.db.commit()
        return {"updated": True}
    except LongInputHardCapExceeded as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except ConversationLongInputIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": exc.code,
                "message": "Durable source integrity verification failed; the edit was not applied.",
            },
        ) from exc
    except ConversationLongInputUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": exc.code,
                "message": "The durable source bound to this message is unavailable; the edit was not applied.",
            },
        ) from exc
    except ConversationLongInputStorageVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": exc.code,
                "message": "The revised durable source could not be stored and verified; the edit was not applied.",
            },
        ) from exc
    except ConversationLongInputAssetError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except crud_chat_memory.LongInputMessageEditConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": exc.code,
                "message": (
                    "Durable long-input messages cannot be edited until metadata-aware revisioning is available."
                ),
            },
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"메시지 수정 실패: {str(exc)}") from exc


async def delete_message(service, *, message_id: UUID) -> dict:
    try:
        result = await crud_chat_memory.delete_message(service.db, message_id, service.user_id)
        if not result["deleted"]:
            raise HTTPException(
                status_code=404 if result["reason"] == "Message not found" else 403,
                detail=result["reason"],
            )

        await service.db.commit()
        session_id_raw = result.get("session_id")
        if session_id_raw:
            try:
                await publish_session_sync_event(service.db, service.user_id, UUID(str(session_id_raw)), service.logger)
            except Exception as exc:
                service.logger.debug("[ConversationRouter] Failed to sync deleted message session event: %s", exc)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"메시지 삭제 실패: {str(exc)}") from exc


async def delete_conversation_turn(service, *, message_id: UUID) -> dict:
    try:
        result = await crud_chat_memory.delete_conversation_turn(service.db, message_id, service.user_id)
        if not result["deleted"]:
            raise HTTPException(
                status_code=404 if result["reason"] == "Message not found" else 403,
                detail=result["reason"],
            )

        await service.db.commit()
        session_id_raw = result.get("session_id")
        if session_id_raw:
            try:
                await publish_session_sync_event(service.db, service.user_id, UUID(str(session_id_raw)), service.logger)
            except Exception as exc:
                service.logger.debug("[ConversationRouter] Failed to sync deleted turn session event: %s", exc)

        session_id = result.get("session_id")
        if session_id:
            from kait_os_main.services.execution_logs.memory_service import get_memory_execution_log_service

            ephemeral_service = get_memory_execution_log_service()
            try:
                await ephemeral_service.cleanup_session(session_id)
                service.logger.debug("Cleaned up ephemeral logs for session: %s", session_id)
            except Exception as cleanup_error:
                service.logger.warning(
                    "Failed to cleanup ephemeral logs for session %s: %s",
                    session_id,
                    cleanup_error,
                )

        return result
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"턴 삭제 실패: {str(exc)}") from exc
