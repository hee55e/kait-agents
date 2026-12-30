"""STT-to-conversation text stream orchestration for the voice domain."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import BackgroundTasks, HTTPException

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.conversation_service import ConversationService


class VoiceTranscribedTurnStreamingMixin:
    """Convert uploaded speech to a normal conversation text stream."""

    async def stream_transcribed_turn_events(
        self,
        *,
        ai_instance_id: UUID,
        session_id: UUID,
        session_seed: UUID,
        audio_bytes: bytes,
        audio_format: str | None,
        background_tasks: BackgroundTasks,
        interrupt_mode: str = "save",
    ) -> AsyncIterator[object]:
        result = await self.transcribe_audio(audio_bytes, audio_format=audio_format or "webm")
        transcribed_text = result.get("text", "")
        if not transcribed_text:
            raise HTTPException(status_code=400, detail="음성 인식에 실패했습니다.")

        turn_request = ConversationTurnRequest(
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            session_seed=session_seed,
            user_message=transcribed_text,
            metadata={"input_type": "voice", "original_format": audio_format},
        )
        service = ConversationService(
            db=None if self.unit_of_work is not None else self.db,
            user=self.user,
            unit_of_work=self.unit_of_work,
        )
        async for event in service.stream_turn(
            turn_request,
            background_tasks,
            interrupt_mode=interrupt_mode,
        ):
            yield event


__all__ = ["VoiceTranscribedTurnStreamingMixin"]
