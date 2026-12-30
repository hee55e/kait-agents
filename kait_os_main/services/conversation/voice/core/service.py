"""Voice conversation service facade composed from focused mixins."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.observability.voice import build_voice_failure_fields, emit_voice_observation
from kait_os_main.db_models.user import User
from kait_os_main.services.conversation.user_identity import resolve_user_uuid

from ..execution import VoiceTTSSynthesisMixin, normalize_tts_spoken_text
from ..flows import (
    VoiceRealtimeSessionMixin,
    VoiceRealtimeStreamingMixin,
    VoiceTranscribedTurnStreamingMixin,
    VoiceTTSStreamingMixin,
    VoiceTwilioCallMixin,
)
from ..runtime import (
    register_playback as register_playback_state,
    resolve_playback_ack as resolve_playback_ack_state,
    resolve_playback_observation_binding as resolve_playback_observation_binding_state,
)

logger = logging.getLogger(__name__)

_STT_CREDENTIAL_SOURCE_LABELS = {
    "explicit": "로컬 직접 입력(local override)",
    "user_env": "사용자 환경변수",
    "process_env": "서버 기본값",
    "none": "설정 없음",
}


def _stt_auth_status_code(exc: BaseException) -> int | None:
    """Return the upstream auth status when a provider rejected the credential."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for candidate in (
            getattr(current, "status_code", None),
            getattr(getattr(current, "response", None), "status_code", None),
        ):
            if isinstance(candidate, int) and candidate in (401, 403):
                return candidate
        current = current.__cause__ or current.__context__
    return None


def _build_stt_auth_failure_detail(*, credential_source: str, status_code: int) -> str:
    """Name the active credential source without exposing any value."""
    source = str(credential_source or "none")
    label = _STT_CREDENTIAL_SOURCE_LABELS.get(source, source)
    if source == "explicit":
        guidance = (
            "음성 설정의 로컬 STT API 키 입력값을 지우거나 올바른 키로 바꾼 뒤 "
            "다시 시도하세요."
        )
    elif source == "user_env":
        guidance = "사용자 환경변수의 STT API 키를 확인하거나 지운 뒤 다시 시도하세요."
    elif source == "process_env":
        guidance = "서버 기본 STT API 키 설정을 확인하세요."
    else:
        guidance = "STT API 키를 설정하세요."
    return (
        f"음성 인식 인증 실패({status_code}): 활성 STT 자격증명 출처는 {label}입니다. "
        f"{guidance}"
    )


class VoiceService(
    VoiceRealtimeSessionMixin,
    VoiceRealtimeStreamingMixin,
    VoiceTranscribedTurnStreamingMixin,
    VoiceTTSStreamingMixin,
    VoiceTTSSynthesisMixin,
    VoiceTwilioCallMixin,
):
    """음성 처리 서비스 - STT/TTS 및 재생 ACK 동기화."""

    def __init__(self, db: AsyncSession | None, user: User, unit_of_work=None):
        self.db = db
        if unit_of_work is None and db is None:
            from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

            unit_of_work = get_orchestration_dependencies().unit_of_work
        self.unit_of_work = unit_of_work
        self.user = user
        self.user_id = resolve_user_uuid(user)
        if self.user_id is None:
            raise HTTPException(status_code=401, detail="Invalid user context")

    def _require_unit_of_work(self):
        if self.unit_of_work is None:
            raise RuntimeError("VoiceService requires a phase-scoped unit_of_work when db is not bound")
        return self.unit_of_work

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        audio_format: str = "webm",
        stt_engine: str | None = None,
        stt_api_key: str | None = None,
        stt_base_url: str | None = None,
        stt_model: str | None = None,
        stt_language: str | None = None,
        stt_prompt: str | None = None,
        stt_task: str | None = None,
    ) -> dict[str, Any]:
        """음성을 텍스트로 변환(STT)."""
        from kait_os_main.services.llm.stt_service import get_stt_provider_for_user

        emit_voice_observation(
            "stt.request.started",
            once_key="stt.request.started",
            observation_layer=5,
            observation_owner="services.llm.stt_service",
            audio_format=str(audio_format or "unknown"),
            audio_bytes=len(audio_bytes),
            stt_engine=str(stt_engine or "default"),
            stt_model=str(stt_model) if stt_model else None,
        )
        stt = None
        try:
            db = self.db
            if db is None:
                async with self._require_unit_of_work().open("voice.stt_provider_load") as provider_db:
                    stt = await get_stt_provider_for_user(
                        provider_db,
                        self.user_id,
                        engine_name=stt_engine,
                        api_key=stt_api_key,
                        base_url=stt_base_url,
                        model=stt_model,
                        language=stt_language,
                        prompt=stt_prompt,
                        task=stt_task,
                    )
                result = await stt.transcribe(audio_bytes, audio_format=audio_format)
                return self._build_stt_result(result)
            stt = await get_stt_provider_for_user(
                db,
                self.user_id,
                engine_name=stt_engine,
                api_key=stt_api_key,
                base_url=stt_base_url,
                model=stt_model,
                language=stt_language,
                prompt=stt_prompt,
                task=stt_task,
            )
            result = await stt.transcribe(audio_bytes, audio_format=audio_format)
            return self._build_stt_result(result)
        except Exception as exc:
            credential_source = str(getattr(stt, "credential_source", "") or "unknown")
            auth_status = _stt_auth_status_code(exc)
            emit_voice_observation(
                "stt.request.failed",
                status="error",
                once_key="stt.request.terminal",
                observation_layer=5,
                observation_owner="services.llm.stt_service",
                **build_voice_failure_fields(
                    stage="stt_provider_request",
                    category="provider",
                    safe_code=(
                        "stt_credential_rejected"
                        if auth_status is not None
                        else "stt_provider_request_failed"
                    ),
                    retryable=False,
                    error=exc,
                ),
                **(
                    {"credential_source": credential_source}
                    if auth_status is not None
                    else {}
                ),
            )
            if auth_status is not None:
                logger.error(
                    "STT credential rejected: status=%s source=%s",
                    auth_status,
                    credential_source,
                )
                raise HTTPException(
                    status_code=auth_status,
                    detail=_build_stt_auth_failure_detail(
                        credential_source=credential_source,
                        status_code=auth_status,
                    ),
                ) from exc
            logger.error("STT failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"음성 인식 실패: {exc}") from exc

    @staticmethod
    def _build_stt_result(result: Any) -> dict[str, Any]:
        text = str(getattr(result, "text", "") or "")
        emit_voice_observation(
            "stt.text.ready",
            once_key="stt.request.terminal",
            observation_layer=5,
            observation_owner="services.llm.stt_service",
            text_available=bool(text.strip()),
            transcript_char_count=len(text),
            language=getattr(result, "language", None),
        )
        return {
            "text": text,
            "language": getattr(result, "language", None),
            "confidence": getattr(result, "confidence", None),
            "segments": getattr(result, "segments", None),
            "words": getattr(result, "words", None),
            "logprobs": getattr(result, "logprobs", None),
            "raw_response": getattr(result, "raw_response", None),
        }

    @staticmethod
    def normalize_spoken_text(text: str) -> str:
        """Return provider-safe spoken text while preserving the rendered source text."""

        return normalize_tts_spoken_text(text)

    @staticmethod
    async def register_playback_binding(
        *,
        playback_id: str,
        session_id: UUID | str | None,
        ai_instance_id: UUID | str | None,
        user_id: UUID,
        capture_id: str | None,
        turn_id: str | None,
        transport: str,
    ) -> None:
        await register_playback_state(
            playback_id=playback_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            capture_id=capture_id,
            turn_id=turn_id,
            transport=transport,
        )

    @staticmethod
    async def resolve_playback_observation_binding(
        *,
        playback_id: str,
        user_id: UUID,
    ) -> dict[str, Any]:
        return await resolve_playback_observation_binding_state(
            playback_id=playback_id,
            user_id=user_id,
        )

    @staticmethod
    async def resolve_playback_ack(
        *,
        playback_id: str,
        user_id: UUID,
        played_segment_ids: list[str],
        active_segment_id: str | None = None,
        active_elapsed_ms: float | None = None,
        active_total_ms: float | None = None,
    ) -> dict[str, Any]:
        return await resolve_playback_ack_state(
            playback_id=playback_id,
            user_id=user_id,
            played_segment_ids=played_segment_ids,
            active_segment_id=active_segment_id,
            active_elapsed_ms=active_elapsed_ms,
            active_total_ms=active_total_ms,
        )


__all__ = ["VoiceService"]
