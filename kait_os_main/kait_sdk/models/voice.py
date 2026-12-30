"""
KAIT SDK Voice Models - Voice input, TTS, and streaming
"""

from uuid import UUID

from pydantic import BaseModel, Field


class VoiceInputRequest(BaseModel):
    """
    음성 입력 요청 (파일 업로드 방식)

    Note: 실제 API는 multipart/form-data를 사용하므로
    SDK에서는 파일을 직접 처리합니다.
    """

    ai_instance_id: UUID
    session_id: UUID | None = None
    format: str = Field("webm", description="오디오 포맷 (webm, mp3, wav 등)")


class VoiceTTSRequest(BaseModel):
    """
    음성 입력 + TTS 응답 요청

    STT로 음성을 텍스트로 변환 → AI 처리 → TTS로 음성 합성
    """

    ai_instance_id: UUID
    session_id: UUID | None = None
    format: str = Field("webm", description="입력 오디오 포맷")
    tts_engine_name: str | None = Field(None, description="TTS 엔진 (generic, elevenlabs, openai 등)")
    tts_voice_name: str | None = Field(None, description="TTS 음성 이름")
    tts_api_key: str | None = Field(None, description="TTS API 키 (client secret)")
    tts_base_url: str | None = Field(None, description="TTS 베이스 URL (generic 전용)")
    tts_model: str | None = Field(None, description="TTS 모델 (generic 전용)")
    stt_engine_name: str | None = Field(None, description="STT 엔진")
    stt_api_key: str | None = Field(None, description="STT API 키")
    stt_base_url: str | None = Field(None, description="STT 베이스 URL")
    stt_model: str | None = Field(None, description="STT 모델")


class VoiceStreamStart(BaseModel):
    """실시간 음성 스트림 시작 요청"""

    ai_instance_id: UUID
    session_id: UUID


class VoiceStreamStartResponse(BaseModel):
    """음성 스트림 시작 응답"""

    stream_id: str
