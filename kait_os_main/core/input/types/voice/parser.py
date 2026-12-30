# voice.py - 음성 입력 파서 (Whisper API 연동)
"""
음성 입력 파서 - OpenAI Whisper API 사용

STT(Speech-to-Text) 변환을 수행합니다.
이 파서는 음성의 '의미'를 해석하지 않으며, 오직 음성 데이터를 텍스트로 변환하는 책임만 가집니다.
"""

import base64
import logging
import os
from datetime import datetime
from typing import Any

from kait_os_main.core.stt_direct import BaseSTTProvider, STTResult, get_stt_provider
from kait_os_main.core.input.base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class VoiceParser(BaseInputParser):
    """
    음성 입력을 텍스트로 변환하는 파서

    지원 형식:
    - mp3, mp4, mpeg, mpga, m4a, wav, webm
    - 최대 25MB
    """

    def __init__(self, provider_name: str | None = None, api_key: str | None = None, model: str | None = None):
        """
        VoiceParser 초기화

        Args:
            provider_name: STT 프로바이더 (예: "generic", "whisper") - None이면 환경변수 사용
            api_key: STT API 키 - None이면 환경변수 사용
            model: STT 모델명 - None이면 환경변수 사용
        """
        # SDK에서 전달받은 값 우선, 없으면 환경변수 사용
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.provider_name = (provider_name or os.getenv("VOICE_STT_PROVIDER", "whisper")).strip().lower()
        self.stt_engine = os.getenv("VOICE_STT_ENGINE", "api").strip().lower()
        if self.stt_engine not in ("api", "local", "auto"):
            self.stt_engine = "api"
        self.model = model or os.getenv("VOICE_STT_MODEL", "whisper-1")
        if self.stt_engine == "api" and not self.api_key:
            logger.warning("OPENAI_API_KEY not set - attempting local STT provider")

    async def parse(self, raw_input: Any, attachments: list | None = None) -> ParsedInput:
        """
        음성을 텍스트로 변환 (또는 텍스트를 그대로 사용)

        Args:
            raw_input: 오디오 바이트, base64 문자열, 또는 일반 텍스트
            attachments: 음성 파일이 첨부파일로 온 경우
        """
        # 음성 모드에서 텍스트를 직접 입력한 경우
        if isinstance(raw_input, str):
            is_data_url = raw_input.startswith("data:audio")
            # 매우 간단한 base64 휴리스틱
            is_likely_base64 = len(raw_input) > 200 and " " not in raw_input
            if not is_data_url and not is_likely_base64:
                logger.info("VoiceParser received plain text, treating as direct voice input.")
                return ParsedInput(
                    text=raw_input,
                    input_type="voice",
                    source="user",
                    timestamp=datetime.now(),
                    parser_metadata={"input_mode": "text_in_voice_mode"},
                )

        try:
            # 오디오 데이터 추출
            audio_data, audio_format = await self._extract_audio_data(raw_input, attachments)
            if not audio_data:
                # 의미없는 fallback 대신 실제 에러 발생
                raise ValueError("No audio data found in voice input")

            provider = self._resolve_provider()
            transcription: STTResult = await provider.transcribe(
                audio_data,
                audio_format=audio_format,
                fallback_to_api=bool(self.api_key),
                mode=self._effective_mode(),
            )

            # 메타데이터 생성
            text = transcription.text
            language = transcription.language or "unknown"

            # 원본 오디오를 attachment로 추가
            final_attachments = list(attachments) if attachments else []
            if not any(att.get("mime", "").startswith("audio/") for att in final_attachments):
                final_attachments.append(
                    {
                        "filename": f"voice_input.{audio_format}",
                        "mime": f"audio/{audio_format}",
                        "content_base64": base64.b64encode(audio_data).decode("utf-8"),
                    }
                )

            return ParsedInput(
                text=text,
                input_type="voice",
                source="user",
                timestamp=datetime.now(),
                language=language,
                intent=None,
                confidence=transcription.confidence,
                attachments=final_attachments,
                parser_metadata={
                    "duration": transcription.duration,
                    "audio_format": audio_format,
                    "segments": transcription.segments or [],
                    "stt_provider": self.provider_name,
                },
            )

        except Exception as e:
            logger.error(f"Voice parsing failed: {e}")
            # 의미없는 fallback 대신 실제 에러 발생
            raise ValueError(f"Voice parsing failed: {str(e)}")

    async def _extract_audio_data(self, raw_input: Any, attachments: list | None) -> (bytes | None, str):
        """오디오 데이터와 포맷을 추출"""
        audio_data = None
        audio_format = "unknown"

        # Case 1: 직접 바이트 데이터
        if isinstance(raw_input, bytes):
            audio_data = raw_input
            audio_format = self._detect_audio_format(audio_data)
            return audio_data, audio_format

        # Case 2: Base64 문자열
        if isinstance(raw_input, str):
            try:
                if raw_input.startswith("data:audio"):
                    header, base64_data = raw_input.split(",", 1)
                    audio_format = header.split("/")[1].split(";")[0]
                    audio_data = base64.b64decode(base64_data)
                else:
                    audio_data = base64.b64decode(raw_input)

                if audio_data:
                    # 포맷을 다시 감지하여 정확도 높임
                    detected_format = self._detect_audio_format(audio_data)
                    if detected_format != "unknown":
                        audio_format = detected_format
                return audio_data, audio_format
            except (ValueError, base64.binascii.Error) as e:
                logger.debug(f"Base64 audio decode failed: {e}")

        # Case 3: 첨부파일에서 찾기
        if attachments:
            for att in attachments:
                if isinstance(att, dict):
                    mime = att.get("mime", "")
                    if mime.startswith("audio/"):
                        content = att.get("content_base64") or att.get("data")
                        if content:
                            audio_data = base64.b64decode(content)
                            audio_format = mime.split("/")[-1]
                            return audio_data, audio_format

        return None, "unknown"

    def _resolve_provider(self) -> BaseSTTProvider:
        try:
            # GenericSTTProvider doesn't accept 'mode' or 'fallback_to_api' parameters
            # It only needs api_key, base_url, and model
            return get_stt_provider(
                self.provider_name,
                api_key=self.api_key,
                model=self.model,
            )
        except ValueError as exc:
            logger.error(f"Unsupported STT provider '{self.provider_name}': {exc}")
            raise

    def _effective_mode(self) -> str:
        if self.stt_engine == "local":
            return "local"
        if self.stt_engine == "auto":
            return "auto"
        if self.stt_engine == "api" and not self.api_key:
            return "local"
        return "api"

    def can_parse(self, raw_input: Any) -> bool:
        """음성 데이터인지 확인"""
        if isinstance(raw_input, bytes):
            return True  # 모든 바이트를 일단 시도
        if isinstance(raw_input, str) and raw_input.startswith("data:audio"):
            return True
        return False

    def _detect_audio_format(self, audio_data: bytes) -> str:
        """오디오 형식 감지"""
        if audio_data.startswith(b"RIFF") and audio_data[8:12] == b"WAVE":
            return "wav"
        elif audio_data.startswith(b"ID3"):
            return "mp3"
        elif audio_data[4:8] in (b"ftypmp42", b"ftypisom"):
            return "mp4"
        elif audio_data.startswith(b"\x1aE\xdf\xa3"):
            return "webm"
        elif audio_data.startswith(b"OggS"):
            return "ogg"
        else:
            return "unknown"
