import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from kait_os_main.contracts.api_routes import VOICE_STREAM_PREFIX
from kait_os_main.core.input import parse as input_parse
from kait_os_main.core.sessions.personal.session_binding import (
    PersonalSessionBindingError,
    require_personal_session_binding,
)
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.conversation.voice import VoiceService
from kait_os_main.services.system.authn import (
    get_current_active_user,
    get_current_active_user_short,
    get_current_active_user_sse,
)

router = APIRouter()
logger = logging.getLogger(__name__)


# In-memory stream registry (process lifetime)
class StreamState:
    __slots__ = (
        "stream_id",
        "owner_id",
        "session_id",
        "ai_instance_id",
        "buffer",
        "queue",
        "created_at",
        "closed",
        "lock",
        "last_emit_ms",
        "bytes_since_emit",
        "last_partial_text",
        "stt_engine",
        "stt_model",
        "stt_api_key",  # STT 설정
    )

    def __init__(self, stream_id: str, owner_id: UUID, session_id: UUID, ai_instance_id: UUID):
        self.stream_id = stream_id
        self.owner_id = owner_id
        self.session_id = session_id
        self.ai_instance_id = ai_instance_id
        self.buffer = bytearray()
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self.created_at = time.time()
        self.closed = False
        self.lock = asyncio.Lock()
        self.last_emit_ms = int(self.created_at * 1000)
        self.bytes_since_emit = 0
        self.last_partial_text = ""
        # STT 설정 (SDK에서 받아서 저장)
        self.stt_engine: str | None = None
        self.stt_model: str | None = None
        self.stt_api_key: str | None = None


STREAMS: dict[str, StreamState] = {}
STREAM_TTL_SECONDS = 600
# Adaptive partial emission controls
PARTIAL_MIN_BYTES = 12000  # base threshold (~0.4–0.8s depending on codec)
PARTIAL_MIN_INTERVAL_MS = 800
PARTIAL_MAX_INTERVAL_MS = 2000
STREAM_QUEUE_RECHECK_SECONDS = 0.25

# TTS text only needs to survive the short hand-off from the final SSE event to
# the audio request and playback-interrupt ACK. Keep that grace window bounded
# by age, count, and bytes.
VOICE_TTS_TTL_SECONDS = 120
VOICE_TTS_MAX_ENTRIES = 256
VOICE_TTS_MAX_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class VoiceTTSText:
    """Owner-bound transient TTS text; a stream UUID is never authority."""

    owner_id: UUID
    text: str
    created_at: float = field(default_factory=time.time)

    @property
    def size_bytes(self) -> int:
        return len(self.text.encode("utf-8"))


# In-memory map for owner-bound TTS texts per (stream_id, seq).
VOICE_TTS_TEXTS: dict[tuple[str, int], VoiceTTSText] = {}


def _put_stream_event_nowait(state: StreamState, event: dict[str, object]) -> None:
    """Insert a control/event record without letting a full client queue stall cleanup."""

    try:
        state.queue.put_nowait(event)
        return
    except asyncio.QueueFull:
        pass

    # The queue is per stream and only mutated on this event loop. Evicting the
    # oldest record gives terminal/control records a deterministic path through
    # a stalled client without growing the queue or awaiting consumer progress.
    try:
        state.queue.get_nowait()
    except asyncio.QueueEmpty:  # pragma: no cover - defensive for custom queues
        pass
    state.queue.put_nowait(event)


def _require_current_open_stream(state: StreamState, *, owner_id: UUID) -> None:
    """Fail closed when an in-flight upload outlives its admitted stream."""

    if state.owner_id != owner_id or state.closed or STREAMS.get(state.stream_id) is not state:
        raise HTTPException(status_code=404, detail="stream not found")


async def _put_stream_event_with_backpressure(state: StreamState, event: dict[str, object]) -> None:
    """Preserve partial-event backpressure while rechecking stream liveness."""

    while True:
        _require_current_open_stream(state, owner_id=state.owner_id)
        try:
            state.queue.put_nowait(event)
            return
        except asyncio.QueueFull:
            pass

        try:
            await asyncio.wait_for(
                state.queue.put(event),
                timeout=STREAM_QUEUE_RECHECK_SECONDS,
            )
            return
        except TimeoutError:
            # A closed/expired stream may leave a full orphan queue. Recheck the
            # registry rather than waiting forever for a consumer that is gone.
            continue


def _cleanup_tts_texts(*, now: float | None = None) -> None:
    """Lazily expire and cap transient owner-bound TTS text."""

    current_time = time.time() if now is None else now
    expired_keys = [
        key for key, item in VOICE_TTS_TEXTS.items() if (current_time - item.created_at) > VOICE_TTS_TTL_SECONDS
    ]
    for key in expired_keys:
        VOICE_TTS_TEXTS.pop(key, None)

    total_bytes = sum(item.size_bytes for item in VOICE_TTS_TEXTS.values())
    if len(VOICE_TTS_TEXTS) <= VOICE_TTS_MAX_ENTRIES and total_bytes <= VOICE_TTS_MAX_BYTES:
        return

    # Stable oldest-first eviction. The key tie-breaker keeps tests and runtime
    # behavior deterministic even when multiple records share a timestamp.
    oldest_first = sorted(
        VOICE_TTS_TEXTS.items(),
        key=lambda pair: (pair[1].created_at, pair[0][0], pair[0][1]),
    )
    for key, item in oldest_first:
        if len(VOICE_TTS_TEXTS) <= VOICE_TTS_MAX_ENTRIES and total_bytes <= VOICE_TTS_MAX_BYTES:
            break
        if VOICE_TTS_TEXTS.pop(key, None) is not None:
            total_bytes -= item.size_bytes


def _store_tts_text(
    *,
    stream_id: str,
    seq: int,
    owner_id: UUID,
    text: str,
    now: float | None = None,
) -> None:
    """Store one bounded TTS hand-off record or reject an oversized record."""

    created_at = time.time() if now is None else now
    item = VoiceTTSText(owner_id=owner_id, text=text, created_at=created_at)
    if item.size_bytes > VOICE_TTS_MAX_BYTES:
        raise HTTPException(status_code=413, detail="TTS text is too large")

    _cleanup_tts_texts(now=created_at)
    VOICE_TTS_TEXTS[(stream_id, seq)] = item
    _cleanup_tts_texts(now=created_at)


def _get_owned_tts_text(*, stream_id: str, seq: int, owner_id: UUID) -> VoiceTTSText | None:
    _cleanup_tts_texts()
    item = VOICE_TTS_TEXTS.get((stream_id, seq))
    if item is None or item.owner_id != owner_id:
        return None
    return item


async def _cleanup_streams():
    now = time.time()
    _cleanup_tts_texts(now=now)
    expired = [sid for sid, st in STREAMS.items() if (now - st.created_at) > STREAM_TTL_SECONDS or st.closed]
    for sid in expired:
        try:
            state = STREAMS.pop(sid, None)
            if state:
                try:
                    _put_stream_event_nowait(state, {"type": "end"})
                except Exception as e:
                    logger.warning(f"Failed to send end signal to stream {sid}: {e}")
        except Exception as e:
            logger.error(f"Failed to cleanup expired stream {sid}: {e}")


async def _run_stt(state: StreamState, is_final: bool, db: AsyncSession) -> str | None:
    # Copy and clear buffer under lock
    async with state.lock:
        if not state.buffer:
            return None
        payload = bytes(state.buffer)
        # Reset buffer for next partial
        if is_final:
            state.buffer = bytearray()

    try:
        # SDK에서 전달받은 STT 설정이 있으면 직접 VoiceParser 생성
        if state.stt_api_key:
            from kait_os_main.core.input.types.voice import VoiceParser

            # VoiceParser를 직접 인스턴스화하여 API 키 전달
            parser = VoiceParser(
                provider_name=state.stt_engine or "generic",
                api_key=state.stt_api_key,
                model=state.stt_model or "whisper-1",
            )

            logger.info(
                f"[VoiceStream] Using SDK-provided STT config: engine={state.stt_engine}, model={state.stt_model}"
            )
            parsed = await parser.parse(payload)
        else:
            # 기본 parser registry 사용 (환경변수 기반)
            parsed = await input_parse("voice", payload)

        text = getattr(parsed, "text", None)
        return text or ""
    except Exception as e:
        logger.warning(f"STT processing failed for stream: {e}", exc_info=True)
        return ""


@router.post("/stream/start")
async def start_voice_stream(
    ai_instance_id: UUID = Form(...),
    session_id: UUID = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    await _cleanup_streams()
    owned_ai = await crud_cognitive_architecture.get_ai_instance(
        db=db,
        ai_instance_id=ai_instance_id,
        user_id=current_user.user_id,
    )
    if owned_ai is None:
        raise HTTPException(status_code=404, detail="Voice session not found")
    try:
        await require_personal_session_binding(
            db,
            session_id=session_id,
            user_id=current_user.user_id,
            ai_instance_id=ai_instance_id,
            allow_create=True,
        )
    except PersonalSessionBindingError as exc:
        logger.warning(
            "[VoiceStream] Session admission denied: reason=%s session=%s user=%s ai=%s",
            exc.reason,
            session_id,
            current_user.user_id,
            ai_instance_id,
        )
        raise HTTPException(status_code=404, detail="Voice session not found") from exc
    sid = str(uuid4())
    STREAMS[sid] = StreamState(
        stream_id=sid, owner_id=current_user.user_id, session_id=session_id, ai_instance_id=ai_instance_id
    )
    return {"stream_id": sid}


@router.get("/stream/events")
async def stream_voice_events(
    stream_id: str,
    current_user: User = Depends(get_current_active_user_sse),
):
    state = STREAMS.get(stream_id)
    if not state or state.owner_id != current_user.user_id:
        raise HTTPException(status_code=404, detail="stream not found")

    _cleanup_tts_texts()

    async def event_generator():
        try:
            # Send initial state
            yield {"event": "message", "data": '{"type":"ready"}'}
            while True:
                item = await state.queue.get()
                if not item or item.get("type") == "end":
                    break
                yield {"event": "message", "data": __import__("json").dumps(item, ensure_ascii=False)}
        finally:
            state.closed = True
            await _cleanup_streams()

    return EventSourceResponse(
        event_generator(), headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
    )


@router.post("/stream/chunk")
async def upload_voice_chunk(
    stream_id: str = Form(...),
    seq: int = Form(...),
    is_last: bool = Form(False),
    format: str | None = Form("webm"),
    audio: UploadFile | None = File(None),
    user_message: str | None = Form(None),  # 텍스트 직접 전송용
    # STT 설정 (SDK에서 전달)
    stt_engine: str | None = Form(None),
    stt_model: str | None = Form(None),
    stt_api_key: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    state = STREAMS.get(stream_id)
    if state is None:
        raise HTTPException(status_code=404, detail="stream not found")
    _require_current_open_stream(state, owner_id=current_user.user_id)

    _cleanup_tts_texts()

    # STT 설정 저장 (SDK에서 전달받은 설정)
    if stt_engine:
        state.stt_engine = stt_engine
        logger.info(f"[VoiceStream] STT engine set: {stt_engine}")
    if stt_model:
        state.stt_model = stt_model
        logger.info(f"[VoiceStream] STT model set: {stt_model}")
    if stt_api_key:
        state.stt_api_key = stt_api_key  # 전체 API 키 저장
        logger.info("[VoiceStream] STT API key received")

    # 텍스트 직접 전송 처리
    if user_message and format == "text":
        logger.info(f"[VoiceStream] Direct text input: {user_message[:50]}...")

        # 텍스트를 바로 SSE로 전송
        if is_last:
            _store_tts_text(
                stream_id=state.stream_id,
                seq=seq,
                owner_id=state.owner_id,
                text=user_message,
            )
            payload = {
                "type": "final",
                "text": user_message,
                "seq": seq,
                "tts_url": f"{VOICE_STREAM_PREFIX}/tts?stream_id={state.stream_id}&seq={seq}",
            }
            _put_stream_event_nowait(state, payload)

            # 스트림 종료 신호 (정리는 SSE 연결 종료 시 자동)
            _put_stream_event_nowait(state, {"type": "end"})
            state.closed = True
            # _cleanup_streams()는 호출하지 않음 - SSE 종료 시 처리됨

        return {"ok": True}

    # 오디오 처리 (기존 로직)
    if not audio:
        return {"ok": True}

    data = await audio.read()
    _require_current_open_stream(state, owner_id=current_user.user_id)
    if not data:
        return {"ok": True}

    async with state.lock:
        _require_current_open_stream(state, owner_id=current_user.user_id)
        state.buffer.extend(data)
        state.bytes_since_emit += len(data)

    # Adaptive partial policy
    now_ms = int(time.time() * 1000)
    elapsed = now_ms - state.last_emit_ms
    emit_partial = False
    if state.bytes_since_emit >= PARTIAL_MIN_BYTES and elapsed >= PARTIAL_MIN_INTERVAL_MS:
        emit_partial = True
    elif elapsed >= PARTIAL_MAX_INTERVAL_MS and len(state.buffer) > 0:
        emit_partial = True

    if emit_partial or is_last:
        text = await _run_stt(state, is_final=is_last, db=db)
        _require_current_open_stream(state, owner_id=current_user.user_id)
        if text:
            normalized_text = str(text)
            if not is_last and normalized_text == state.last_partial_text:
                state.last_emit_ms = now_ms
                state.bytes_since_emit = 0
            else:
                payload = {"type": "final" if is_last else "partial", "text": normalized_text, "seq": seq}
                if is_last:
                    _store_tts_text(
                        stream_id=state.stream_id,
                        seq=seq,
                        owner_id=state.owner_id,
                        text=normalized_text,
                    )
                    payload["tts_url"] = f"{VOICE_STREAM_PREFIX}/tts?stream_id={state.stream_id}&seq={seq}"
                    state.last_partial_text = normalized_text
                else:
                    state.last_partial_text = normalized_text
                if is_last:
                    _put_stream_event_nowait(state, payload)
                else:
                    await _put_stream_event_with_backpressure(state, payload)
                state.last_emit_ms = now_ms
                state.bytes_since_emit = 0

    if is_last:
        # Signal end to SSE after sending final
        _put_stream_event_nowait(state, {"type": "end"})
        state.closed = True
        # ❌ Don't cleanup immediately! SSE connection will clean it up when it disconnects
        # await _cleanup_streams()

    return {"ok": True}


@router.get("/stream/tts")
async def stream_tts_audio(
    stream_id: str,
    seq: int,
    current_user: User = Depends(get_current_active_user_short),
):
    item = _get_owned_tts_text(stream_id=stream_id, seq=seq, owner_id=current_user.user_id)
    if item is None:
        raise HTTPException(status_code=404, detail="tts not found")
    text = item.text
    spoken_text = VoiceService.normalize_spoken_text(text)

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.llm.tts_service import get_tts_provider_for_user

    try:
        async with AsyncSessionLocal() as db:
            tts = await get_tts_provider_for_user(db, current_user.user_id)
    except Exception as e:
        logger.warning(f"[VoiceStream] Failed to get TTS provider for user: {e}")
        from kait_os_main.services.llm.tts_service import get_tts_provider

        tts = get_tts_provider("placeholder")

    async def gen():
        if not spoken_text:
            return
        async for chunk in tts.synthesize_stream(spoken_text):
            yield chunk

    headers = {"Cache-control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
    return StreamingResponse(gen(), media_type="audio/mpeg", headers=headers)


@router.post("/stream/interrupt")
async def interrupt_tts_stream(
    stream_id: str = Form(...),
    seq: int = Form(0),
    played_chars: int = Form(0),
    played_segment_ids_json: str | None = Form(None),
    active_segment_id: str | None = Form(None),
    active_elapsed_ms: float | None = Form(None),
    active_total_ms: float | None = Form(None),
    current_user: User = Depends(get_current_active_user),
):
    """
    TTS 재생 중단 상태 보고 (대화 기록 저장 없음)

    Args:
        stream_id: 음성 스트림 ID
        seq: 시퀀스 번호 (중단된 TTS 세그먼트)
        played_chars: 실제 재생된 문자 수 (deprecated fallback)
        played_segment_ids_json: 완료 재생된 segment ID 목록(JSON array 문자열)
        active_segment_id: 현재 재생 중인 segment ID
        active_elapsed_ms: 현재 segment 재생 경과 시간(ms)
        active_total_ms: 현재 segment 전체 길이(ms)

    Returns:
        중단된 재생 범위 및 메타데이터
    """
    # A final SSE event closes and removes the stream registry entry before
    # client playback necessarily finishes.  The owner-bound hand-off record
    # therefore remains the authority for a post-cleanup playback interrupt.
    state = STREAMS.get(stream_id)
    if state is not None and state.owner_id != current_user.user_id:
        raise HTTPException(status_code=404, detail="Stream not found or access denied")

    # 원본 전체 텍스트 가져오기
    tts_item = _get_owned_tts_text(stream_id=stream_id, seq=seq, owner_id=current_user.user_id)
    if state is None and tts_item is None:
        raise HTTPException(status_code=404, detail="Stream not found or access denied")
    if tts_item is None:
        logger.warning(f"[VoiceStream] No TTS text found for stream {stream_id} seq {seq}")
        return {"interrupted": True, "partial_text": "", "played_chars": 0, "total_chars": 0}
    full_text = tts_item.text

    played_segment_ids: list[str] = []
    if played_segment_ids_json:
        try:
            parsed = json.loads(played_segment_ids_json)
            if isinstance(parsed, list):
                played_segment_ids = [str(item) for item in parsed if item is not None]
        except json.JSONDecodeError:
            logger.warning("[VoiceStream] Invalid played_segment_ids_json payload")

    segment_mode_used = bool(played_segment_ids or active_segment_id)
    segment_id = f"{stream_id}:{seq}"

    # 세그먼트 기반 우선, 없으면 played_chars fallback
    if segment_mode_used:
        played_set = set(played_segment_ids)
        if segment_id in played_set:
            played_chars = len(full_text)
            partial_text = full_text
        elif active_segment_id and active_segment_id == segment_id:
            ratio = 0.0
            if active_total_ms and active_total_ms > 0 and active_elapsed_ms and active_elapsed_ms > 0:
                ratio = max(0.0, min(1.0, active_elapsed_ms / active_total_ms))
            played_chars = int(len(full_text) * ratio)
            partial_text = full_text[:played_chars]
        else:
            played_chars = 0
            partial_text = ""
    else:
        played_chars = max(0, min(int(played_chars), len(full_text)))
        partial_text = full_text[:played_chars] if played_chars > 0 else full_text

    logger.info(f"[VoiceStream] Interrupting stream {stream_id} at {played_chars}/{len(full_text)} chars")

    # This endpoint reports playback interruption only. STT/TTS follow-along
    # text is not a canonical assistant turn and must never be projected into
    # durable chat history here; the normal conversation persistence owner has
    # already stored any real model response.

    # 스트림 종료
    if state is not None:
        state.closed = True
        try:
            _put_stream_event_nowait(
                state,
                {
                    "type": "interrupted",
                    "partial_text": partial_text,
                    "played_chars": played_chars,
                    "total_chars": len(full_text),
                    "completion_ratio": played_chars / len(full_text) if len(full_text) > 0 else 0,
                    "playback_mode": "segment_ack" if segment_mode_used else "played_chars_legacy",
                },
            )
        except Exception as e:
            logger.warning(f"[VoiceStream] Failed to send interrupted event to queue: {e}")

    # 정리
    VOICE_TTS_TEXTS.pop((stream_id, seq), None)
    await _cleanup_streams()

    return {
        "interrupted": True,
        "partial_text": partial_text,
        "played_chars": played_chars,
        "total_chars": len(full_text),
        "completion_ratio": played_chars / len(full_text) if len(full_text) > 0 else 0,
        "playback_mode": "segment_ack" if segment_mode_used else "played_chars_legacy",
    }


@router.post("/elevenlabs/models")
async def get_elevenlabs_models(
    api_key: Annotated[str, Form()],
    _current_user: Annotated[User, Depends(get_current_active_user_short)],
):
    """
    Get available ElevenLabs TTS models.

    The API key is accepted only in an authenticated request body.
    """
    if not api_key:
        raise HTTPException(status_code=400, detail="API key is required")

    try:
        from kait_os_main.core.tts_direct.providers.elevenlabs.provider import ElevenLabsTTSProvider

        provider = ElevenLabsTTSProvider(api_key=api_key)
        models = await provider.get_available_models()
        return models
    except Exception as e:
        logger.warning(
            "[VoiceStream] ElevenLabs model discovery failed: error_type=%s",
            type(e).__name__,
        )
        raise HTTPException(status_code=500, detail="Failed to fetch ElevenLabs models") from None


@router.post("/elevenlabs/voices")
async def get_elevenlabs_voices(
    api_key: Annotated[str, Form()],
    _current_user: Annotated[User, Depends(get_current_active_user_short)],
):
    """
    Get available ElevenLabs voices.

    The API key is accepted only in an authenticated request body.
    """
    if not api_key:
        raise HTTPException(status_code=400, detail="API key is required")

    try:
        from kait_os_main.core.tts_direct.providers.elevenlabs.provider import ElevenLabsTTSProvider

        provider = ElevenLabsTTSProvider(api_key=api_key)
        voices = await provider.get_available_voices()
        return {"voices": voices}  # Wrap in object for consistency
    except Exception as e:
        logger.warning(
            "[VoiceStream] ElevenLabs voice discovery failed: error_type=%s",
            type(e).__name__,
        )
        raise HTTPException(status_code=500, detail="Failed to fetch ElevenLabs voices") from None
