"""In-memory playback state store for voice streaming acknowledgements."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import UUID

from fastapi import HTTPException

from ..contracts import VoicePlaybackSegment, VoicePlaybackState

PLAYBACK_TTL_SECONDS = 1800

VOICE_PLAYBACKS: dict[str, VoicePlaybackState] = {}
VOICE_PLAYBACK_LOCK = asyncio.Lock()


def cleanup_playbacks(now_ts: float | None = None) -> None:
    now_ts = now_ts or time.time()
    expired_ids = [
        playback_id
        for playback_id, state in VOICE_PLAYBACKS.items()
        if (now_ts - state.updated_at) > PLAYBACK_TTL_SECONDS
    ]
    for playback_id in expired_ids:
        VOICE_PLAYBACKS.pop(playback_id, None)


async def register_playback(
    *,
    playback_id: str,
    session_id: UUID | str | None,
    ai_instance_id: UUID | str | None,
    user_id: UUID,
    capture_id: str | None = None,
    turn_id: str | None = None,
    transport: str | None = None,
) -> None:
    normalized_session_id = _normalize_optional_uuid(session_id, field_name="session_id")
    normalized_ai_instance_id = _normalize_optional_uuid(ai_instance_id, field_name="ai_instance_id")
    async with VOICE_PLAYBACK_LOCK:
        cleanup_playbacks()
        existing = VOICE_PLAYBACKS.get(playback_id)
        if existing is not None:
            if existing.user_id != user_id:
                raise ValueError("playback_id is already bound to another user")
            _assert_compatible_binding(
                field_name="session_id",
                existing=existing.session_id,
                incoming=normalized_session_id,
            )
            _assert_compatible_binding(
                field_name="ai_instance_id",
                existing=existing.ai_instance_id,
                incoming=normalized_ai_instance_id,
            )
            _assert_compatible_binding(
                field_name="capture_id",
                existing=existing.capture_id,
                incoming=capture_id,
            )
            _assert_compatible_binding(
                field_name="turn_id",
                existing=existing.turn_id,
                incoming=turn_id,
            )
            _assert_compatible_binding(
                field_name="transport",
                existing=existing.transport,
                incoming=transport,
            )
            existing.session_id = existing.session_id or normalized_session_id
            existing.ai_instance_id = existing.ai_instance_id or normalized_ai_instance_id
            existing.capture_id = existing.capture_id or capture_id
            existing.turn_id = existing.turn_id or turn_id
            existing.transport = existing.transport or transport
            existing.updated_at = time.time()
            return

        VOICE_PLAYBACKS[playback_id] = VoicePlaybackState(
            playback_id=playback_id,
            session_id=normalized_session_id,
            ai_instance_id=normalized_ai_instance_id,
            user_id=user_id,
            capture_id=capture_id,
            turn_id=turn_id,
            transport=transport,
        )


async def append_playback_segment(
    *,
    playback_id: str | None,
    segment_id: str,
    segment_index: int,
    text: str,
    spoken_text: str | None = None,
) -> None:
    if not playback_id or not text:
        return

    async with VOICE_PLAYBACK_LOCK:
        state = VOICE_PLAYBACKS.get(playback_id)
        if not state:
            return
        state.segments.append(
            VoicePlaybackSegment(
                segment_id=segment_id,
                segment_index=segment_index,
                text=text,
                spoken_text=spoken_text,
            )
        )
        state.updated_at = time.time()


async def finalize_playback(
    *,
    playback_id: str | None,
    full_text_parts: list[str],
    full_spoken_text_parts: list[str] | None = None,
) -> None:
    if not playback_id:
        return

    async with VOICE_PLAYBACK_LOCK:
        state = VOICE_PLAYBACKS.get(playback_id)
        if not state:
            return
        state.full_text = "".join(full_text_parts).strip()
        state.full_spoken_text = "".join(full_spoken_text_parts or []).strip()
        state.updated_at = time.time()


async def resolve_playback_ack(
    *,
    playback_id: str,
    user_id: UUID,
    played_segment_ids: list[str],
    active_segment_id: str | None = None,
    active_elapsed_ms: float | None = None,
    active_total_ms: float | None = None,
) -> dict[str, Any]:
    if not playback_id:
        return _empty_ack_response()

    async with VOICE_PLAYBACK_LOCK:
        cleanup_playbacks()
        state = VOICE_PLAYBACKS.get(playback_id)
        if not state:
            return _empty_ack_response()
        if state.user_id != user_id:
            raise HTTPException(status_code=403, detail="voice playback access denied")

        partial_text = _resolve_partial_text(
            state=state,
            played_segment_ids=played_segment_ids,
            active_segment_id=active_segment_id,
            active_elapsed_ms=active_elapsed_ms,
            active_total_ms=active_total_ms,
        )
        total_text = state.full_text or "".join(seg.text for seg in state.segments).strip()
        completion_ratio = (len(partial_text) / len(total_text)) if total_text else 0.0

        return {
            "partial_text": partial_text,
            "total_text": total_text,
            "completion_ratio": completion_ratio,
            "session_id": str(state.session_id) if state.session_id else None,
            "ai_instance_id": str(state.ai_instance_id) if state.ai_instance_id else None,
        }


async def resolve_playback_observation_binding(
    *,
    playback_id: str,
    user_id: UUID,
) -> dict[str, Any]:
    """Return server-owned correlation for one authenticated playback receipt."""

    async with VOICE_PLAYBACK_LOCK:
        cleanup_playbacks()
        state = VOICE_PLAYBACKS.get(playback_id)
        if state is None or state.user_id != user_id:
            raise HTTPException(status_code=404, detail="voice playback not found")
        return {
            "capture_id": state.capture_id,
            "turn_id": state.turn_id,
            "transport": state.transport,
            "session_id": str(state.session_id) if state.session_id else None,
            "ai_instance_id": str(state.ai_instance_id) if state.ai_instance_id else None,
        }


def _normalize_optional_uuid(value: UUID | str | None, *, field_name: str) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{field_name} must be a valid UUID") from exc


def _assert_compatible_binding(*, field_name: str, existing: Any, incoming: Any) -> None:
    if existing is not None and incoming is not None and existing != incoming:
        raise ValueError(f"playback_id {field_name} binding mismatch")


def build_segment_id(*, playback_id: str | None, user_id: UUID, segment_index: int) -> str:
    base = playback_id or f"user-{user_id}"
    return f"{base}:{segment_index}"


def _resolve_partial_text(
    *,
    state: VoicePlaybackState,
    played_segment_ids: list[str],
    active_segment_id: str | None,
    active_elapsed_ms: float | None,
    active_total_ms: float | None,
) -> str:
    played_set = set(played_segment_ids or [])
    partial_parts: list[str] = []

    for segment in sorted(state.segments, key=lambda item: item.segment_index):
        if segment.segment_id in played_set:
            partial_parts.append(segment.text)
            continue
        if active_segment_id and segment.segment_id == active_segment_id:
            partial_parts.append(
                _resolve_active_segment_text(
                    text=segment.text,
                    active_elapsed_ms=active_elapsed_ms,
                    active_total_ms=active_total_ms,
                )
            )
            break
        break

    return "".join(partial_parts).strip()


def _resolve_active_segment_text(*, text: str, active_elapsed_ms: float | None, active_total_ms: float | None) -> str:
    if not text:
        return ""

    ratio = 0.0
    if active_total_ms and active_total_ms > 0 and active_elapsed_ms and active_elapsed_ms > 0:
        ratio = max(0.0, min(1.0, active_elapsed_ms / active_total_ms))
    if ratio <= 0:
        return ""

    chars = int(len(text) * ratio)
    return text[:chars]


def _empty_ack_response() -> dict[str, Any]:
    return {"partial_text": "", "total_text": "", "completion_ratio": 0.0}


def _cleanup_playbacks(now_ts: float | None = None) -> None:
    """Backward-compatible alias."""
    cleanup_playbacks(now_ts=now_ts)


__all__ = [
    "PLAYBACK_TTL_SECONDS",
    "VOICE_PLAYBACKS",
    "VOICE_PLAYBACK_LOCK",
    "_cleanup_playbacks",
    "append_playback_segment",
    "build_segment_id",
    "cleanup_playbacks",
    "finalize_playback",
    "register_playback",
    "resolve_playback_observation_binding",
    "resolve_playback_ack",
]
