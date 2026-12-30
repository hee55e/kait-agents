import asyncio
import json
import logging
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user, get_current_active_user_sse

logger = logging.getLogger(__name__)

# aiortc imports
RTC_IMPORT_ERROR = None
try:
    from aiortc import RTCPeerConnection, RTCSessionDescription
    from av.audio.resampler import AudioResampler
except Exception as e:
    RTCPeerConnection = None  # type: ignore
    RTC_IMPORT_ERROR = str(e)

router = APIRouter()


class RTCStreamState:
    __slots__ = (
        "stream_id",
        "owner_id",
        "session_id",
        "ai_instance_id",
        "pc",
        "queue",
        "closed",
        "pcm_buffer",
        "lock",
        "last_emit_ms",
        "bytes_since_emit",
        "last_partial_text",
    )

    def __init__(self, stream_id: str, owner_id: UUID, session_id: UUID, ai_instance_id: UUID):
        self.stream_id = stream_id
        self.owner_id = owner_id
        self.session_id = session_id
        self.ai_instance_id = ai_instance_id
        self.pc: RTCPeerConnection | None = None
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self.closed = False
        self.pcm_buffer = bytearray()
        self.lock = asyncio.Lock()
        self.last_emit_ms = int(time.time() * 1000)
        self.bytes_since_emit = 0
        self.last_partial_text = ""


RTC_STREAMS: dict[str, RTCStreamState] = {}
RTC_TTL_SECONDS = 600

# Adaptive partial policy
PARTIAL_MIN_BYTES = 16000
PARTIAL_MIN_INTERVAL_MS = 800
PARTIAL_MAX_INTERVAL_MS = 2000

# TTS map for final segments
RTC_TTS_TEXTS: dict[tuple[str, int], str] = {}


async def _cleanup_streams():
    """만료된 RTC 스트림을 정리합니다."""
    now = time.time()
    expired = [
        sid for sid, st in RTC_STREAMS.items() if st.closed or (now - (st.last_emit_ms / 1000)) > RTC_TTL_SECONDS
    ]
    for sid in expired:
        try:
            st = RTC_STREAMS.pop(sid, None)
            if st and st.queue:
                try:
                    await st.queue.put({"type": "end"})
                except Exception as e:
                    logger.debug(f"Failed to send end signal to queue for stream {sid}: {e}")
            if st and st.pc:
                try:
                    await st.pc.close()
                except Exception as e:
                    logger.debug(f"Failed to close peer connection for stream {sid}: {e}")
        except Exception as e:
            logger.warning(f"Error during stream cleanup for {sid}: {e}", exc_info=True)


def _wav_header(num_bytes: int, sample_rate: int = 16000, channels: int = 1, bits_per_sample: int = 16) -> bytes:
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    data_size = num_bytes
    riff_size = 36 + data_size
    header = bytearray()
    header.extend(b"RIFF")
    header.extend(riff_size.to_bytes(4, "little"))
    header.extend(b"WAVE")
    header.extend(b"fmt ")
    header.extend((16).to_bytes(4, "little"))  # PCM fmt chunk size
    header.extend((1).to_bytes(2, "little"))  # PCM format
    header.extend((channels).to_bytes(2, "little"))
    header.extend((sample_rate).to_bytes(4, "little"))
    header.extend((byte_rate).to_bytes(4, "little"))
    header.extend((block_align).to_bytes(2, "little"))
    header.extend((bits_per_sample).to_bytes(2, "little"))
    header.extend(b"data")
    header.extend((data_size).to_bytes(4, "little"))
    return bytes(header)


async def _run_stt_pcm(pcm_bytes: bytes) -> str:
    # Wrap PCM16 mono 16kHz bytes to WAV and call input parser
    try:
        from kait_os_main.core.input import parse as input_parse

        wav = _wav_header(len(pcm_bytes)) + pcm_bytes
        parsed = await input_parse("voice", wav)
        return getattr(parsed, "text", "")
    except Exception:
        return ""


@router.post("/rtc/offer")
async def rtc_offer(
    sdp: str = Form(...),
    type: str = Form("offer"),
    ai_instance_id: UUID = Form(...),
    session_id: UUID = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if RTCPeerConnection is None:
        detail = "aiortc/av not available"
        if RTC_IMPORT_ERROR:
            detail += f": {RTC_IMPORT_ERROR}"
        raise HTTPException(status_code=500, detail=detail)

    await _cleanup_streams()
    stream_id = str(uuid4())
    state = RTCStreamState(
        stream_id=stream_id, owner_id=current_user.user_id, session_id=session_id, ai_instance_id=ai_instance_id
    )
    RTC_STREAMS[stream_id] = state

    pc = RTCPeerConnection()
    state.pc = pc

    @pc.on("track")
    async def on_track(track):
        if track.kind != "audio":
            return
        # Setup resampler to PCM16 mono 16kHz
        resampler = AudioResampler(format="s16", layout="mono", rate=16000)
        try:
            while not state.closed:
                frame = await track.recv()
                for f in resampler.resample(frame):
                    # Convert to bytes
                    pcm = f.planes[0].to_bytes()
                    async with state.lock:
                        state.pcm_buffer.extend(pcm)
                        state.bytes_since_emit += len(pcm)

                # Adaptive partial
                now_ms = int(time.time() * 1000)
                elapsed = now_ms - state.last_emit_ms
                do_emit = False
                async with state.lock:
                    if state.bytes_since_emit >= PARTIAL_MIN_BYTES and elapsed >= PARTIAL_MIN_INTERVAL_MS:
                        do_emit = True
                    elif elapsed >= PARTIAL_MAX_INTERVAL_MS and len(state.pcm_buffer) > 0:
                        do_emit = True

                if do_emit:
                    async with state.lock:
                        chunk = bytes(state.pcm_buffer)
                        state.pcm_buffer = bytearray()
                        state.bytes_since_emit = 0
                        state.last_emit_ms = now_ms
                    text = await _run_stt_pcm(chunk)
                    if text and text != state.last_partial_text:
                        state.last_partial_text = text
                        await state.queue.put({"type": "partial", "text": text})
        except Exception as e:
            logger.error(f"[VoiceRTC] Error in audio track processing for stream {stream_id}: {e}", exc_info=True)

    # Create answer
    offer = RTCSessionDescription(sdp=sdp, type=type)
    await pc.setRemoteDescription(offer)
    answer = await pc.createAnswer()
    await pc.setLocalDescription(answer)
    return {"stream_id": stream_id, "sdp": pc.localDescription.sdp, "type": pc.localDescription.type}


@router.get("/rtc/events")
async def rtc_events(
    stream_id: str,
    current_user: User = Depends(get_current_active_user_sse),
):
    state = RTC_STREAMS.get(stream_id)
    if not state or state.owner_id != current_user.user_id:
        raise HTTPException(status_code=404, detail="stream not found")

    async def gen():
        try:
            yield {"event": "message", "data": json.dumps({"type": "ready"})}
            while True:
                item = await state.queue.get()
                if not item or item.get("type") == "end":
                    break
                yield {"event": "message", "data": json.dumps(item, ensure_ascii=False)}
        finally:
            state.closed = True
            await _cleanup_streams()

    return EventSourceResponse(gen(), headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@router.post("/rtc/close")
async def rtc_close(
    stream_id: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    state = RTC_STREAMS.get(stream_id)
    if not state or state.owner_id != current_user.user_id:
        raise HTTPException(status_code=404, detail="stream not found")
    state.closed = True
    await state.queue.put({"type": "end"})
    try:
        if state.pc:
            await state.pc.close()
    except Exception as e:
        logger.warning(f"[VoiceRTC] Error closing PeerConnection for stream {stream_id}: {e}")
    await _cleanup_streams()
    return {"ok": True}
