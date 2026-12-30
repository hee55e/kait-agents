"""Upload audio attachments through the Files API so ``input_audio`` can address them.

The audio-understanding contract's primary path is a Files API upload with
``purpose=user_data`` followed by an ``input_audio`` content part carrying the
returned ``file_id``. KAIT implemented the wire — ``input_audio`` accepts a data
URL or a ``file_id`` — but had no upload producer, so every audio attachment
travelled inline and was capped at the 50 MiB inline ceiling.

Ordering is the same constraint as video: the formatter is synchronous and the
upload is I/O, so the upload runs on the request copy *before* request
formatting. The session message is never rewritten: a provider file id must not
become durable conversation state the owner cannot see or revoke.

Lifetime follows the video upload policy unchanged, for the same reasons:

1. The server owns the hard deadline — every upload declares ``expires_after``
   at the API minimum (one hour), which still holds after a crash or restart.
2. Reuse is bounded well inside that deadline (half of it), so a cached id
   cannot lapse mid-stream.
3. Deletion is eager but never early — only entries already past the reuse
   window are deleted, so a retried request that still holds an id is safe.

Two deliberate exclusions:

* **Raw PCM stays inline.** A raw stream needs a ``format`` object, and a
  ``file_id`` part cannot carry one. A 20-minute 16 kHz mono PCM clip is ~38 MiB,
  which fits the inline ceiling anyway.
* **Chat Completions never uploads.** ``input_audio`` exists only on Responses,
  so an upload there would spend quota on a reference nothing can address.
"""
from __future__ import annotations

import logging
from typing import Any, NamedTuple

from .video_upload import (
    _content_digest,
    _credential_scope,
    _create_uploaded_file,
    _decode_inline_bytes,
    _delete_uploaded_files,
    _now,
)

logger = logging.getLogger(__name__)

# The Files API refuses an upload larger than 100 MiB.
_MAX_AUDIO_UPLOAD_BYTES = 100 * 1024 * 1024

# The six audio containers the audio-understanding contract accepts. ``.pcm`` is
# listed so the extension resolves, but it is never uploaded (see module docstring).
_AUDIO_MEDIA_TYPES_BY_EXTENSION = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".pcm": "audio/pcm",
}

_RAW_PCM_MEDIA_TYPE = "audio/pcm"

# Content-addressed and scoped per credential, exactly like the video cache: a
# Files API id is owned by the credential that uploaded it, and clients are
# pooled per credential, so a content-only key would hand one account's file id
# to another account's request.
_UPLOADED_AUDIO_FILE_IDS: dict[str, "_UploadedAudio"] = {}
_MAX_CACHED_UPLOADS = 64

_UPLOAD_SERVER_TTL_SECONDS = 60 * 60
_UPLOAD_REUSE_SECONDS = 30 * 60

if _UPLOAD_REUSE_SECONDS >= _UPLOAD_SERVER_TTL_SECONDS:  # pragma: no cover - import guard
    raise RuntimeError(
        "audio upload reuse window must be shorter than the declared server expiry"
    )


def _entry_is_reusable(entry: "_UploadedAudio", now: float) -> bool:
    """Whether a cached id is still inside this module's own reuse window."""
    return now - entry.uploaded_at < _UPLOAD_REUSE_SECONDS


class _UploadedAudio(NamedTuple):
    """One cached upload: the id, when it was uploaded, and who owns it."""

    file_id: str
    uploaded_at: float
    credential_scope: str


def _resolve_audio_media_type(mime_type: Any, filename: Any) -> str | None:
    """Resolve an audio media type from an explicit hint or a filename."""
    if isinstance(mime_type, str):
        normalized = mime_type.partition(";")[0].strip().lower()
        if normalized.startswith("audio/"):
            return normalized
    name = str(filename or "").strip().lower()
    for extension, resolved in _AUDIO_MEDIA_TYPES_BY_EXTENSION.items():
        if name.endswith(extension):
            return resolved
    return None


def _extension_for(media_type: str) -> str:
    for extension, resolved in _AUDIO_MEDIA_TYPES_BY_EXTENSION.items():
        if resolved == media_type:
            return extension
    return ".mp3"


def _inline_audio_payload(part: dict[str, Any]) -> bytes | None:
    for key in ("data", "content_base64", "file_data", "content", "audio_url"):
        value = part.get(key)
        if isinstance(value, dict):
            value = value.get("data") or value.get("url")
        decoded = _decode_inline_bytes(value)
        if decoded:
            return decoded
    return None


def _part_audio_media_type(part: dict[str, Any]) -> str | None:
    mime = part.get("mime_type") or part.get("media_type") or part.get("mime")
    return _resolve_audio_media_type(mime, part.get("filename") or part.get("name"))


def _attach_audio_file_id(part: dict[str, Any], file_id: str, media_type: str) -> dict[str, Any]:
    """Drop the inline payload and keep only the uploaded reference.

    Removing the bytes is what makes the formatter emit ``input_audio(file_id)``
    instead of re-sending a data URL: the inline form is the fallback, and the
    upload exists so the recording is not re-encoded on every turn.
    """
    updated = {
        key: value
        for key, value in part.items()
        if key not in {"data", "content_base64", "file_data", "content", "audio_url"}
    }
    updated["file_id"] = file_id
    updated.setdefault("mime_type", media_type)
    return updated


_INLINE_AUDIO_PART_TYPES = {"inline_data", "audio", "audio_url"}


def _message_role_and_content(message: Any) -> tuple[str, Any]:
    if isinstance(message, dict):
        return str(message.get("role") or "").strip().lower(), message.get("content")
    return (
        str(getattr(message, "role", "") or "").strip().lower(),
        getattr(message, "content", None),
    )


def _model_declares_audio(provider: Any) -> bool:
    capability_check = getattr(provider, "supports_capability", None)
    if not callable(capability_check):
        return False
    try:
        return bool(capability_check("audio"))
    except Exception:  # noqa: BLE001 - capability probe must not break the request
        return False


def _audio_upload_block_reason(provider: Any) -> str | None:
    """Why this transport cannot upload audio, or None when it can.

    A transport whose backend has no Files API route (the Codex OAuth
    backend-api answers ``files.create`` with 404) still accepts inline
    ``input_audio``. Attempting the upload there spends a doomed round-trip on
    every audio request before the inline fallback runs, so the transport
    declares the block and the upload is skipped outright.
    """
    reason = getattr(provider, "audio_upload_block_reason", None)
    return reason.strip() if isinstance(reason, str) and reason.strip() else None


async def _materialize_message_audio(provider: Any, message: Any) -> tuple[Any, int]:
    """Return a copy of one message with inline audio bytes replaced by a reference."""
    role, content = _message_role_and_content(message)
    if role != "user" or not isinstance(content, list):
        return message, 0

    uploaded = 0
    updated_parts = list(content)
    for index, part in enumerate(content):
        if not isinstance(part, dict):
            continue
        if part.get("type") not in _INLINE_AUDIO_PART_TYPES:
            continue
        if isinstance(part.get("file_id"), str) and part["file_id"].strip():
            continue

        media_type = _part_audio_media_type(part)
        if not media_type or media_type == _RAW_PCM_MEDIA_TYPE:
            # Raw PCM needs a ``format`` object, which a file_id part cannot carry.
            continue

        data = _inline_audio_payload(part)
        if not data:
            continue

        filename = str(part.get("filename") or part.get("name") or "").strip()
        file_id = await upload_audio_bytes(
            provider,
            data,
            filename=filename or f"attachment{_extension_for(media_type)}",
            media_type=media_type,
        )
        if not file_id:
            continue
        updated_parts[index] = _attach_audio_file_id(part, file_id, media_type)
        uploaded += 1

    if not uploaded:
        return message, 0
    return {**message, "content": updated_parts}, uploaded


async def upload_audio_attachments(provider: Any, messages: Any) -> tuple[Any, int]:
    """Upload inline audio attachments before the request is formatted.

    Returns ``(messages, uploaded)``. The returned list is a new list when any
    part was rewritten, so the caller formats the uploaded shape while the
    session keeps its original inline bytes. A clip whose upload fails is left
    inline, so the formatter still sends the data URL rather than a reference
    the provider cannot resolve.
    """
    if not isinstance(messages, list) or not messages:
        return messages, 0

    try:
        if not provider._should_use_responses_api(messages):
            # ``input_audio`` exists only on Responses.
            return messages, 0
    except Exception:  # noqa: BLE001 - routing probe must not break the request
        return messages, 0

    if not _model_declares_audio(provider):
        logger.info(
            "[OpenAI] Model %s does not declare audio; not uploading audio attachments",
            getattr(provider, "model", "unknown"),
        )
        return messages, 0

    blocked = _audio_upload_block_reason(provider)
    if blocked:
        logger.info(
            "[OpenAI] Audio upload not attempted for %s: %s",
            getattr(provider, "model", "unknown"),
            blocked,
        )
        return messages, 0

    updated_messages: list[Any] = []
    uploaded = 0
    changed = False
    for message in messages:
        updated, count = await _materialize_message_audio(provider, message)
        updated_messages.append(updated)
        uploaded += count
        changed = changed or count > 0
    return (updated_messages if changed else messages), uploaded


async def _remember_upload(
    provider: Any,
    cache_key: str,
    file_id: str,
    credential_scope: str,
) -> None:
    now = _now()
    if len(_UPLOADED_AUDIO_FILE_IDS) >= _MAX_CACHED_UPLOADS:
        overflow = len(_UPLOADED_AUDIO_FILE_IDS) - _MAX_CACHED_UPLOADS + 1
        deletable: list[str] = []
        for stale_key in list(_UPLOADED_AUDIO_FILE_IDS)[:overflow]:
            entry = _UPLOADED_AUDIO_FILE_IDS.pop(stale_key, None)
            if entry is None:
                continue
            if entry.credential_scope != credential_scope:
                # Another account owns this id; this client cannot delete it.
                continue
            if _entry_is_reusable(entry, now):
                # Still inside the reuse window: a retry may hold this id.
                continue
            deletable.append(entry.file_id)
        await _delete_uploaded_files(provider, deletable, kind="audio")
    _UPLOADED_AUDIO_FILE_IDS[cache_key] = _UploadedAudio(
        file_id=file_id,
        uploaded_at=now,
        credential_scope=credential_scope,
    )


def reset_audio_upload_cache() -> None:
    """Test hook: forget uploaded ids so a contract test starts clean.

    Deliberately deletes nothing: a test reset is not a statement that the files
    are done, and reaching the Files API from a test hook would make every test
    that resets the cache perform real provider I/O.
    """
    _UPLOADED_AUDIO_FILE_IDS.clear()


async def upload_audio_bytes(
    provider: Any,
    data: bytes,
    *,
    filename: str,
    media_type: str,
) -> str | None:
    """Upload one clip and return its file id, or None when it cannot be sent."""
    if not data:
        return None
    blocked = _audio_upload_block_reason(provider)
    if blocked:
        logger.info("[OpenAI] Audio upload skipped for %s: %s", filename, blocked)
        return None
    if len(data) > _MAX_AUDIO_UPLOAD_BYTES:
        logger.warning(
            "[OpenAI] Audio attachment %s is %s bytes, above the 100 MiB Files API limit; "
            "keeping it inline",
            filename,
            len(data),
        )
        return None

    digest = _content_digest(data)
    credential_scope = _credential_scope(provider)
    cache_key = f"{credential_scope}:{digest}"

    now = _now()
    cached = _UPLOADED_AUDIO_FILE_IDS.get(cache_key)
    if cached is not None:
        if _entry_is_reusable(cached, now):
            return cached.file_id
        # Past the reuse window: this id must not be handed to a new request.
        _UPLOADED_AUDIO_FILE_IDS.pop(cache_key, None)
        await _delete_uploaded_files(provider, [cached.file_id], kind="audio")

    client = getattr(provider, "client", None)
    create = getattr(getattr(client, "files", None), "create", None)
    if not callable(create):
        logger.warning("[OpenAI] Files API is unavailable on this client; cannot upload audio")
        return None

    try:
        uploaded = await _create_uploaded_file(create, filename, data, media_type, kind="audio")
    except Exception as exc:  # noqa: BLE001 - provider/transport failure must not kill the turn
        logger.warning(
            "[OpenAI] Audio upload failed for %s (%s): %s",
            filename,
            media_type,
            exc,
        )
        return None

    file_id = getattr(uploaded, "id", None)
    if not isinstance(file_id, str) or not file_id.strip():
        logger.warning("[OpenAI] Audio upload returned no file id for %s", filename)
        return None

    resolved_id = file_id.strip()
    await _remember_upload(provider, cache_key, resolved_id, credential_scope)
    logger.info("[OpenAI] Uploaded audio %s as %s (%s bytes)", filename, resolved_id, len(data))
    return resolved_id
