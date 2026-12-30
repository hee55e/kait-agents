"""
Voice Resource

API wrapper for voice/audio operations (STT, TTS, streaming).

Supports:
- Basic voice input/output
- Real-time audio streaming (chunked)
- WebRTC real-time streaming
- TTS interruption
- ElevenLabs integration
"""

import json
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.contracts.api_routes import VOICE_ELEVENLABS_PREFIX, VOICE_RTC_PREFIX, VOICE_STREAM_PREFIX
from kait_os_main.kait_sdk.models import SSEEvent
from kait_os_main.kait_sdk.resources.base import BaseResource


class VoiceResource(BaseResource):
    """
    Voice API operations.

    Handles voice input/output, STT, TTS, and real-time audio streaming.
    """

    async def chat(
        self,
        ai_instance_id: UUID,
        audio_file: Path | bytes,
        session_id: UUID | None = None,
        audio_format: str = "webm",
    ) -> AsyncGenerator[SSEEvent, None]:
        """
        Voice input → AI chat (text response, streaming).

        Args:
            ai_instance_id: AI instance ID
            audio_file: Audio file path or bytes
            session_id: Optional session ID
            audio_format: Audio format (webm, mp3, wav)

        Yields:
            SSEEvent: Streaming events

        Example:
            >>> async for event in client.voice.chat(
            ...     ai_instance_id=ai_id,
            ...     audio_file=Path("question.webm")
            ... ):
            ...     if event.event == "llm_token":
            ...         print(event.data["token"], end="")
        """
        from uuid import uuid4

        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        if not session_id:
            session_id = uuid4()

        # Prepare audio data
        if isinstance(audio_file, Path):
            with open(audio_file, "rb") as f:
                audio_data = f.read()
            filename = audio_file.name
        else:
            audio_data = audio_file
            filename = f"audio.{audio_format}"

        headers = await self._auth.get_headers()

        files = {"audio": (filename, audio_data, f"audio/{audio_format}")}
        data = {
            "ai_instance_id": str(ai_instance_id),
            "session_id": str(session_id),
            "format": audio_format,
        }

        async with self._http_client.stream(
            "POST",
            f"{self._base_url}/api/v1/conversation/voice",
            files=files,
            data=data,
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                yield event

    async def chat_with_tts(
        self,
        ai_instance_id: UUID,
        audio_file: Path | bytes | None = None,
        text_message: str | None = None,
        session_id: UUID | None = None,
        audio_format: str = "webm",
        tts_engine: str | None = None,
        tts_voice: str | None = None,
        tts_api_key: str | None = None,
        stt_engine: str | None = None,
        stt_api_key: str | None = None,
    ) -> bytes:
        """
        Voice/text input → AI → TTS audio response.

        Args:
            ai_instance_id: AI instance ID
            audio_file: Audio input (optional, can use text_message instead)
            text_message: Text input (optional)
            session_id: Optional session ID
            audio_format: Input audio format
            tts_engine: TTS engine (generic, elevenlabs, openai, etc.)
            tts_voice: TTS voice name
            tts_api_key: TTS API key
            stt_engine: STT engine
            stt_api_key: STT API key

        Returns:
            Audio bytes (TTS response)

        Example:
            >>> audio_response = await client.voice.chat_with_tts(
            ...     ai_instance_id=ai_id,
            ...     text_message="Hello",
            ...     tts_engine="elevenlabs",
            ...     tts_voice="Rachel"
            ... )
            >>> with open("response.mp3", "wb") as f:
            ...     f.write(audio_response)
        """
        headers = await self._auth.get_headers()

        files = {}
        data = {
            "ai_instance_id": str(ai_instance_id),
            "format": audio_format,
        }

        if audio_file:
            if isinstance(audio_file, Path):
                with open(audio_file, "rb") as f:
                    audio_data = f.read()
                filename = audio_file.name
            else:
                audio_data = audio_file
                filename = f"audio.{audio_format}"

            files["audio"] = (filename, audio_data, f"audio/{audio_format}")

        if text_message:
            data["user_message"] = text_message
        if session_id:
            data["session_id"] = str(session_id)
        if tts_engine:
            data["tts_engine_name"] = tts_engine
        if tts_voice:
            data["tts_voice_name"] = tts_voice
        if tts_api_key:
            data["tts_api_key"] = tts_api_key
        if stt_engine:
            data["stt_engine_name"] = stt_engine
        if stt_api_key:
            data["stt_api_key"] = stt_api_key

        response = await self._http_client.post(
            f"{self._base_url}/api/v1/conversation/voice/tts",
            files=files,
            data=data,
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.content

    async def start_stream(
        self,
        ai_instance_id: UUID,
        session_id: UUID,
    ) -> str:
        """
        Start real-time voice stream.

        Args:
            ai_instance_id: AI instance ID
            session_id: Session ID

        Returns:
            stream_id for subsequent operations

        Example:
            >>> stream_id = await client.voice.start_stream(ai_id, session_id)
            >>> # Upload chunks
            >>> await client.voice.upload_chunk(stream_id, 0, chunk_data)
        """
        response = await self._request(
            "POST",
            f"{VOICE_STREAM_PREFIX}/start",
            data={
                "ai_instance_id": str(ai_instance_id),
                "session_id": str(session_id),
            },
        )
        return response["stream_id"]

    async def upload_chunk(
        self,
        stream_id: str,
        seq: int,
        audio_chunk: bytes,
        is_last: bool = False,
        audio_format: str = "webm",
    ) -> dict[str, Any]:
        """
        Upload audio chunk to real-time stream.

        Args:
            stream_id: Stream ID from start_stream()
            seq: Sequence number (0, 1, 2, ...)
            audio_chunk: Audio data bytes
            is_last: True if this is the last chunk
            audio_format: Audio format

        Returns:
            Upload result

        Example:
            >>> await client.voice.upload_chunk(
            ...     stream_id, seq=0, audio_chunk=chunk1
            ... )
            >>> await client.voice.upload_chunk(
            ...     stream_id, seq=1, audio_chunk=chunk2, is_last=True
            ... )
        """
        headers = await self._auth.get_headers()

        files = {"audio": (f"chunk_{seq}.{audio_format}", audio_chunk, f"audio/{audio_format}")}
        data = {
            "stream_id": stream_id,
            "seq": str(seq),
            "is_last": str(is_last).lower(),
            "format": audio_format,
        }

        response = await self._http_client.post(
            f"{self._base_url}{VOICE_STREAM_PREFIX}/chunk",
            files=files,
            data=data,
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.json()

    async def listen_stream_events(
        self,
        stream_id: str,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Listen to voice stream events (STT results, TTS URLs).

        Args:
            stream_id: Stream ID

        Yields:
            Event dict

        Example:
            >>> async for event in client.voice.listen_stream_events(stream_id):
            ...     if event["type"] == "final":
            ...         print(f"Recognized: {event['text']}")
            ...         tts_url = event.get("tts_url")
        """
        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        headers = await self._auth.get_headers()
        token = headers.get("Authorization", "").replace("Bearer ", "")

        async with self._http_client.stream(
            "GET",
            f"{self._base_url}{VOICE_STREAM_PREFIX}/events",
            params={"stream_id": stream_id, "token": token},
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                if event.event == "message":
                    yield event.data

    async def get_stream_tts(
        self,
        stream_id: str,
        seq: int,
    ) -> bytes:
        """
        Download TTS audio from stream.

        Args:
            stream_id: Stream ID
            seq: Sequence number

        Returns:
            Audio bytes

        Example:
            >>> tts_audio = await client.voice.get_stream_tts(stream_id, seq=1)
            >>> with open("response.mp3", "wb") as f:
            ...     f.write(tts_audio)
        """
        headers = await self._auth.get_headers()

        response = await self._http_client.get(
            f"{self._base_url}{VOICE_STREAM_PREFIX}/tts",
            params={"stream_id": stream_id, "seq": seq},
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.content

    # ===== WebRTC Real-time Streaming =====

    async def start_rtc_stream(
        self,
        ai_instance_id: UUID,
        session_id: UUID,
        sdp_offer: str,
        sdp_type: str = "offer",
    ) -> dict[str, str]:
        """
        Start WebRTC real-time audio stream.

        Args:
            ai_instance_id: AI instance ID
            session_id: Session ID
            sdp_offer: SDP offer from client
            sdp_type: SDP type (default: "offer")

        Returns:
            Dict with stream_id, sdp (answer), and type

        Example:
            >>> # Get SDP offer from WebRTC peer connection
            >>> rtc_answer = await client.voice.start_rtc_stream(
            ...     ai_id, session_id, sdp_offer="v=0\\r\\no=..."
            ... )
            >>> stream_id = rtc_answer["stream_id"]
            >>> sdp_answer = rtc_answer["sdp"]
            >>> # Set remote description on peer connection
        """
        headers = await self._auth.get_headers()

        data = {
            "sdp": sdp_offer,
            "type": sdp_type,
            "ai_instance_id": str(ai_instance_id),
            "session_id": str(session_id),
        }

        response = await self._http_client.post(
            f"{self._base_url}{VOICE_RTC_PREFIX}/offer",
            data=data,
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.json()

    async def listen_rtc_events(
        self,
        stream_id: str,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Listen to WebRTC stream events (real-time STT results).

        Args:
            stream_id: Stream ID from start_rtc_stream()

        Yields:
            Event dict with type and data

        Example:
            >>> async for event in client.voice.listen_rtc_events(stream_id):
            ...     if event["type"] == "partial":
            ...         print(f"Recognizing: {event['text']}")
            ...     elif event["type"] == "ready":
            ...         print("RTC stream ready")
        """
        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        headers = await self._auth.get_headers()
        token = headers.get("Authorization", "").replace("Bearer ", "")

        async with self._http_client.stream(
            "GET",
            f"{self._base_url}{VOICE_RTC_PREFIX}/events",
            params={"stream_id": stream_id, "token": token},
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                if event.event == "message":
                    yield event.data

    async def close_rtc_stream(
        self,
        stream_id: str,
    ) -> dict[str, bool]:
        """
        Close WebRTC stream connection.

        Args:
            stream_id: Stream ID to close

        Returns:
            {"ok": True}

        Example:
            >>> await client.voice.close_rtc_stream(stream_id)
        """
        headers = await self._auth.get_headers()

        data = {"stream_id": stream_id}

        response = await self._http_client.post(
            f"{self._base_url}{VOICE_RTC_PREFIX}/close",
            data=data,
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.json()

    # ===== Stream Control =====

    async def interrupt_stream(
        self,
        stream_id: str,
        seq: int = 0,
        played_chars: int | None = None,
        played_segment_ids: list[str] | None = None,
        active_segment_id: str | None = None,
        active_elapsed_ms: float | None = None,
        active_total_ms: float | None = None,
    ) -> dict[str, Any]:
        """
        Interrupt TTS playback and report partial playback.

        This reports client playback state and does not write chat history.

        Args:
            stream_id: Stream ID
            seq: Sequence number of interrupted segment
            played_chars: Number of characters actually played (deprecated fallback)
            played_segment_ids: Fully played segment IDs
            active_segment_id: Currently playing segment ID
            active_elapsed_ms: Elapsed playback time of active segment
            active_total_ms: Total playback time of active segment

        Returns:
            Dict with interrupted status and partial text

        Example:
            >>> result = await client.voice.interrupt_stream(
            ...     stream_id, seq=1, played_chars=50
            ... )
            >>> print(f"Interrupted: {result['partial_text']}")
            >>> print(f"Completion: {result['completion_ratio']:.1%}")
        """
        headers = await self._auth.get_headers()

        data = {
            "stream_id": stream_id,
            "seq": str(seq),
        }
        if played_chars is not None:
            data["played_chars"] = str(played_chars)
        if played_segment_ids is not None:
            data["played_segment_ids_json"] = json.dumps(played_segment_ids)
        if active_segment_id is not None:
            data["active_segment_id"] = active_segment_id
        if active_elapsed_ms is not None:
            data["active_elapsed_ms"] = str(active_elapsed_ms)
        if active_total_ms is not None:
            data["active_total_ms"] = str(active_total_ms)

        response = await self._http_client.post(
            f"{self._base_url}{VOICE_STREAM_PREFIX}/interrupt",
            data=data,
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.json()

    # ===== ElevenLabs Helpers =====

    async def get_elevenlabs_models(
        self,
        api_key: str,
    ) -> list[dict[str, Any]]:
        """
        Get available ElevenLabs TTS models.

        Args:
            api_key: ElevenLabs API key

        Returns:
            List of model dicts

        Example:
            >>> models = await client.voice.get_elevenlabs_models("sk_...")
            >>> for model in models:
            ...     print(f"{model['model_id']}: {model['name']}")
        """
        headers = await self._auth.get_headers()
        response = await self._http_client.post(
            f"{self._base_url}{VOICE_ELEVENLABS_PREFIX}/models",
            data={"api_key": api_key},
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.json()

    async def get_elevenlabs_voices(
        self,
        api_key: str,
    ) -> dict[str, list[dict[str, Any]]]:
        """
        Get available ElevenLabs voices.

        Args:
            api_key: ElevenLabs API key

        Returns:
            {"voices": [{"voice_id": "...", "name": "...", ...}, ...]}

        Example:
            >>> result = await client.voice.get_elevenlabs_voices("sk_...")
            >>> for voice in result["voices"]:
            ...     print(f"{voice['name']}: {voice['voice_id']}")
        """
        headers = await self._auth.get_headers()
        response = await self._http_client.post(
            f"{self._base_url}{VOICE_ELEVENLABS_PREFIX}/voices",
            data={"api_key": api_key},
            headers=headers,
        )

        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)

        return response.json()
