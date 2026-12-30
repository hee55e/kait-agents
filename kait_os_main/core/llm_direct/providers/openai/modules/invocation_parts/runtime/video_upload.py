"""Upload video attachments through the Files API so a reference can address them.

``video_read`` is a hosted tool: the request carries
``input_video_reference(execution=server, file_id=...)``, and that file id only
exists after the bytes are uploaded with ``purpose=user_data``. KAIT had no
upload path, so every video attachment stayed a metadata block even though the
wire contract was already implemented. This module owns that upload and nothing
else: it does not decode video, extract frames, or assemble audio clips.

Ordering matters. The formatter demotes a video part that has no ``file_id`` to a
metadata block, so the upload must run *before* request formatting, not after it.
That makes this two steps around formatting: :func:`upload_video_attachments`
rewrites the attachment parts, and :func:`admit_video_read_tool` adds the tool to
the already-built request kwargs only when a reference actually survived.

Uploading is I/O while the formatter is synchronous, which is the other reason
the upload cannot live inside it.

Two invariants keep this honest, and both are pinned by contract tests:

* A file id belongs to the credential that uploaded it, so the upload cache is
  scoped per credential. Keying it by content alone would hand one account's
  file id to another account's request, since clients are pooled per credential
  and several accounts live in one process.
* The upload is gated on the model declaring ``video_read``. Uploading for a
  model that cannot read the clip spends the owner's quota to send a reference
  no tool can address; the part stays a metadata block instead.

Lifetime policy
---------------

An uploaded file is a provider object, so it outlives the request that created
it and costs storage until something removes it. Three rules bound it, and each
one covers a failure the others cannot:

1. **The server owns the hard deadline.** Every upload declares
   ``expires_after`` at the API minimum (one hour). A client-side cleanup cannot
   run after ``kill -9``, a crash, or a restart, and the cache is process memory
   that dies with the process; the declared expiry is the only thing that still
   holds then. It is also why the cache is not persisted: a durable file id
   would be a durable dependency on an object the owner cannot see.
2. **Reuse is bounded well inside that deadline.** A cached id is reused for at
   most ``_UPLOAD_REUSE_SECONDS``, which is deliberately shorter than the
   declared expiry. A hit at the very edge of the server deadline could expire
   mid-stream and turn a working request into a 404, so the reuse window leaves
   headroom instead of trusting the deadline exactly.
3. **Deletion is eager but never early.** ``files.delete`` runs when an entry
   leaves the cache — a lookup found it past the reuse window, or the 64-entry
   cap evicted it — and only for entries already past that window. A younger
   file is never deleted, because a retry reuses the same request kwargs and
   still holds its id; deleting it there would 404 a request that was merely
   retried. Nothing in :func:`prepare_video_request` deletes, for the same
   reason.

Deletion is best-effort: a failure is logged and left to the declared expiry
rather than failing the turn. It also only ever uses the credential that
uploaded the file, because a file id is owned by its uploader — an entry evicted
from another account's scope is dropped from the map and left to its own expiry
instead of being deleted with the wrong client.

There is no conversation-end signal in this layer, so "the questions are done"
is approximated by time rather than observed. If a session-close hook ever
exists, releasing that session's ids is a small addition here; inventing the
hook now would mean shipping a caller that never runs.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import time
from collections.abc import Mapping
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

# The Files API refuses an upload larger than 100 MiB.
_MAX_VIDEO_UPLOAD_BYTES = 100 * 1024 * 1024

_VIDEO_MEDIA_TYPES_BY_EXTENSION = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
    ".mpeg": "video/mpeg",
    ".mpg": "video/mpeg",
}

# A file id is content-addressed, so the same clip is uploaded once and reused
# across turns instead of spending the owner's quota on every request. The map is
# bounded because a long session can see many distinct clips.
#
# Keys are ``<credential scope>:<digest>``, never the digest alone: a Files API
# id is owned by the credential that uploaded it, and clients are pooled per
# credential, so a content-only key would let one account's request carry
# another account's file id.
_UPLOADED_VIDEO_FILE_IDS: dict[str, "_UploadedVideo"] = {}
_MAX_CACHED_UPLOADS = 64

# The Files API accepts an expiry between one hour and 30 days, so one hour is
# the shortest deadline it can be asked to enforce.
_UPLOAD_SERVER_TTL_SECONDS = 60 * 60

# How long a cached id may be reused. Must stay below the declared expiry: a hit
# at the deadline would expire while the request is still streaming.
_UPLOAD_REUSE_SECONDS = 30 * 60

if _UPLOAD_REUSE_SECONDS >= _UPLOAD_SERVER_TTL_SECONDS:  # pragma: no cover - import guard
    raise RuntimeError(
        "video upload reuse window must be shorter than the declared server expiry"
    )


class _UploadedVideo(NamedTuple):
    """One cached upload: the id, when it was uploaded, and who owns it."""

    file_id: str
    uploaded_at: float
    credential_scope: str

_INLINE_PART_TYPES = {"inline_data", "video", "video_url"}
_HOSTED_TOOL = {"type": "video_read", "execution": "server"}


def _resolve_video_media_type(mime_type: Any, filename: Any) -> str | None:
    """Resolve a video media type from an explicit hint or a filename."""
    if isinstance(mime_type, str) and mime_type.strip().lower().startswith("video/"):
        return mime_type.strip().lower()
    name = str(filename or "").strip().lower()
    for extension, resolved in _VIDEO_MEDIA_TYPES_BY_EXTENSION.items():
        if name.endswith(extension):
            return resolved
    return None


def _decode_inline_bytes(value: Any) -> bytes | None:
    """Decode inline base64, tolerating a data-URL prefix."""
    if not isinstance(value, str) or not value.strip():
        return None
    payload = value.strip()
    if payload.startswith("data:"):
        _, _, payload = payload.partition(",")
        payload = payload.strip()
    if not payload:
        return None
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None


def _content_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _credential_scope(provider: Any) -> str:
    """Identify the provider account a file id belongs to.

    The scope only has to distinguish accounts, so it is hashed rather than
    stored verbatim: the cache must not retain an API key in plaintext just to
    namespace a file id. The Codex OAuth client carries its account identity in
    ``default_headers`` rather than ``api_key``, so both are read.
    """
    client = getattr(provider, "client", None)
    parts: list[str] = []

    for candidate in (
        getattr(provider, "_resolved_api_key", None),
        getattr(client, "api_key", None),
    ):
        if isinstance(candidate, str) and candidate.strip():
            parts.append(candidate.strip())
            break

    base_url = getattr(client, "base_url", None)
    if base_url is not None:
        parts.append(str(base_url))

    headers = getattr(client, "default_headers", None)
    if isinstance(headers, Mapping):
        parts.append(
            "&".join(f"{key}={headers[key]}" for key in sorted(headers, key=str))
        )

    if not parts:
        return "default"
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def _model_declares_video_read(provider: Any, *, execution: str = "server") -> bool:
    """Check the effective transport, processor preference and worker authority."""
    from kait_os_main.core.agents.worker_adapter import filter_worker_native_tools
    from kait_os_main.core.llm_direct.runtime_scope import resolve_runtime_scope_value

    config = getattr(provider, "config", None)
    selected = resolve_runtime_scope_value(config, "use_video_read")
    options = resolve_runtime_scope_value(config, "video_read")
    if selected is not None and selected is not True:
        return False
    if execution == "client" and (not isinstance(options, Mapping) or selected is not True):
        return False
    if isinstance(options, Mapping) and (
        options.get("enabled") is False or options.get("execution", "server") != execution
    ):
        return False
    if not filter_worker_native_tools(config, [{"type": "video_read", "execution": execution}]):
        return False
    capability_check = getattr(provider, "supports_capability", None)
    if not callable(capability_check):
        return False
    try:
        return bool(capability_check("video_read"))
    except Exception:  # noqa: BLE001 - capability probe must not break the request
        return False


def _now() -> float:
    """Monotonic clock seam, so the reuse window is testable without sleeping."""
    return time.monotonic()


def _entry_is_reusable(entry: _UploadedVideo, now: float) -> bool:
    return now - entry.uploaded_at < _UPLOAD_REUSE_SECONDS


def _rejects_expiry_parameter(exc: Exception) -> bool:
    """Whether a failed create failed only because it carried ``expires_after``.

    The parameter is documented for ``purpose=user_data`` on the OpenAI API, but
    KAIT also points this provider at compatible gateways. Distinguishing a
    rejected parameter from a real upload failure keeps the fallback from
    doubling the load on genuine errors.
    """
    if getattr(exc, "status_code", None) not in (400, 422):
        return False
    return "expires" in str(exc).lower()


async def _create_uploaded_file(
    create: Any,
    filename: str,
    data: bytes,
    media_type: str,
    *,
    kind: str = "video",
) -> Any:
    """Create the file with a server-side expiry, degrading if it is unsupported.

    The expiry is what still cleans up after a process that never gets to run
    any cleanup, so it is requested on every upload. A gateway that rejects the
    parameter still gets a working upload, just without that backstop.
    """
    file = (filename, data, media_type)
    try:
        return await create(
            file=file,
            purpose="user_data",
            expires_after={"anchor": "created_at", "seconds": _UPLOAD_SERVER_TTL_SECONDS},
        )
    except Exception as exc:  # noqa: BLE001 - re-raised below unless it is the parameter
        if not _rejects_expiry_parameter(exc):
            raise
        logger.warning(
            "[OpenAI] Endpoint rejected expires_after (%s); uploading %s without a "
            "server-side expiry",
            exc,
            kind,
        )
        return await create(file=file, purpose="user_data")


async def _delete_uploaded_files(provider: Any, file_ids: list[str], *, kind: str = "video") -> int:
    """Delete uploaded files with the client that owns them, best-effort.

    A delete failure is not the turn's problem: the file already carries a
    declared expiry, so the worst case is that the provider removes it later
    than this call would have.
    """
    if not file_ids:
        return 0

    client = getattr(provider, "client", None)
    delete = getattr(getattr(client, "files", None), "delete", None)
    if not callable(delete):
        logger.warning(
            "[OpenAI] Files API delete is unavailable; leaving %d uploaded %s(s) to "
            "their declared expiry",
            len(file_ids),
            kind,
        )
        return 0

    deleted = 0
    for file_id in file_ids:
        try:
            await delete(file_id)
        except Exception as exc:  # noqa: BLE001 - cleanup must never fail the turn
            logger.warning(
                "[OpenAI] Could not delete uploaded %s %s (%s); it will expire on its "
                "declared schedule instead",
                kind,
                file_id,
                exc,
            )
            continue
        deleted += 1

    if deleted:
        logger.info("[OpenAI] Deleted %d uploaded %s file(s) past their reuse window", deleted, kind)
    return deleted


async def _remember_upload(
    provider: Any,
    cache_key: str,
    file_id: str,
    credential_scope: str,
) -> None:
    now = _now()
    if len(_UPLOADED_VIDEO_FILE_IDS) >= _MAX_CACHED_UPLOADS:
        # Drop the oldest insertions; uploads are cheap to repeat, memory is not.
        overflow = len(_UPLOADED_VIDEO_FILE_IDS) - _MAX_CACHED_UPLOADS + 1
        deletable: list[str] = []
        for stale_key in list(_UPLOADED_VIDEO_FILE_IDS)[:overflow]:
            entry = _UPLOADED_VIDEO_FILE_IDS.pop(stale_key, None)
            if entry is None:
                continue
            if entry.credential_scope != credential_scope:
                # Another account owns this id; this client cannot delete it, and
                # using the wrong client would only produce a permission error.
                continue
            if _entry_is_reusable(entry, now):
                # Still inside the reuse window, so a retry may hold this id in its
                # request kwargs. Dropping the mapping is enough; the declared
                # expiry removes the file.
                continue
            deletable.append(entry.file_id)
        await _delete_uploaded_files(provider, deletable)
    _UPLOADED_VIDEO_FILE_IDS[cache_key] = _UploadedVideo(
        file_id=file_id,
        uploaded_at=now,
        credential_scope=credential_scope,
    )


def reset_upload_cache() -> None:
    """Test hook: forget uploaded ids so a contract test starts clean.

    This deliberately does not delete anything: a test reset is not a statement
    that the files are done, and reaching the Files API from a test hook would
    make every test that resets the cache perform real provider I/O.
    """
    _UPLOADED_VIDEO_FILE_IDS.clear()


async def upload_video_bytes(
    provider: Any,
    data: bytes,
    *,
    filename: str,
    media_type: str,
) -> str | None:
    """Upload one clip and return its file id, or None when it cannot be sent."""
    if not data:
        return None
    if len(data) > _MAX_VIDEO_UPLOAD_BYTES:
        logger.warning(
            "[OpenAI] Video attachment %s is %s bytes, above the 100 MiB Files API limit; "
            "keeping it as a metadata block",
            filename,
            len(data),
        )
        return None

    digest = _content_digest(data)
    credential_scope = _credential_scope(provider)
    cache_key = f"{credential_scope}:{digest}"

    now = _now()
    cached = _UPLOADED_VIDEO_FILE_IDS.get(cache_key)
    if cached is not None:
        if _entry_is_reusable(cached, now):
            return cached.file_id
        # Past the reuse window, so this id must not be handed to a new request:
        # the declared expiry is close enough that it could lapse mid-stream.
        # The key already carries this credential's scope, so this client owns it.
        _UPLOADED_VIDEO_FILE_IDS.pop(cache_key, None)
        await _delete_uploaded_files(provider, [cached.file_id])

    client = getattr(provider, "client", None)
    create = getattr(getattr(client, "files", None), "create", None)
    if not callable(create):
        logger.warning("[OpenAI] Files API is unavailable on this client; cannot upload video")
        return None

    try:
        uploaded = await _create_uploaded_file(create, filename, data, media_type)
    except Exception as exc:  # noqa: BLE001 - provider/transport failure must not kill the turn
        logger.warning(
            "[OpenAI] Video upload failed for %s (%s): %s",
            filename,
            media_type,
            exc,
        )
        return None

    file_id = getattr(uploaded, "id", None)
    if not isinstance(file_id, str) or not file_id.strip():
        logger.warning("[OpenAI] Video upload returned no file id for %s", filename)
        return None

    resolved_id = file_id.strip()
    await _remember_upload(provider, cache_key, resolved_id, credential_scope)
    logger.info("[OpenAI] Uploaded video %s as %s (%s bytes)", filename, resolved_id, len(data))
    return resolved_id


def _inline_video_payload(part: dict[str, Any]) -> bytes | None:
    for key in ("data", "content_base64", "file_data", "content"):
        decoded = _decode_inline_bytes(part.get(key))
        if decoded:
            return decoded
    return None


def _extension_for(media_type: str) -> str:
    for extension, resolved in _VIDEO_MEDIA_TYPES_BY_EXTENSION.items():
        if resolved == media_type:
            return extension
    return ".mp4"


def _attach_file_id(part: dict[str, Any], file_id: str) -> dict[str, Any]:
    """Keep UCF attachment identity on the detached request only."""
    updated = dict(part)
    updated["file_id"] = file_id
    updated["execution"] = "server"
    return updated


def _message_role_and_content(message: Any) -> tuple[str, Any]:
    if isinstance(message, dict):
        return str(message.get("role") or "").strip().lower(), message.get("content")
    return (
        str(getattr(message, "role", "") or "").strip().lower(),
        getattr(message, "content", None),
    )


async def _materialize_message_videos(provider: Any, message: Any) -> tuple[Any, int]:
    """Return a copy of one message with inline video bytes replaced by a reference."""
    role, content = _message_role_and_content(message)
    if role != "user":
        # A function output cannot carry a native video reference.
        return message, 0
    if not isinstance(content, list):
        return message, 0

    uploaded = 0
    updated_parts = list(content)
    for index, part in enumerate(content):
        if not isinstance(part, dict):
            continue
        if part.get("type") not in _INLINE_PART_TYPES or part.get("execution", "server") != "server":
            # Never upload bytes the subsequent translator cannot consume.
            continue
        if isinstance(part.get("file_id"), str) and part["file_id"].strip():
            continue

        filename = str(part.get("filename") or part.get("name") or "").strip()
        media_type = _resolve_video_media_type(
            part.get("mime_type") or part.get("media_type") or part.get("mime"),
            filename,
        )
        if not media_type:
            continue

        data = _inline_video_payload(part)
        if not data:
            # A URL or runtime path is not fetchable here; only bytes can be uploaded.
            continue

        file_id = await upload_video_bytes(
            provider,
            data,
            filename=filename or f"attachment{_extension_for(media_type)}",
            media_type=media_type,
        )
        if not file_id:
            continue
        updated_parts[index] = _attach_file_id(part, file_id)
        uploaded += 1

    if not uploaded:
        return message, 0
    return _replace_message_content(message, updated_parts), uploaded


def _replace_message_content(message: Any, content: list[Any]) -> Any:
    """Copy a message with new content, never mutating the caller's row.

    The attachment part is rewritten for this request only: persisting a
    provider file id into the session's own message would make conversation
    state depend on a provider object the owner cannot see or revoke.
    """
    if isinstance(message, dict):
        updated = dict(message)
        updated["content"] = content
        return updated
    try:
        from dataclasses import replace

        return replace(message, content=content)
    except Exception:  # noqa: BLE001 - unknown message shape keeps the original
        logger.debug("[OpenAI] Could not copy message for video upload", exc_info=True)
        return message


async def upload_video_attachments(provider: Any, messages: Any) -> tuple[Any, int]:
    """Upload inline video attachments before the request is formatted.

    Returns ``(messages, uploaded)``. The returned list is a new list when any
    part was rewritten, so the caller formats the uploaded shape while the
    session keeps its original inline bytes. A video attachment whose upload
    fails is left untouched, so the formatter still demotes it to a metadata
    block rather than sending a reference the provider cannot resolve.
    """
    if not isinstance(messages, list) or not messages:
        return messages, 0

    try:
        if not provider._should_use_responses_api(messages):
            # ``video_read`` and ``input_video_reference`` exist only on Responses.
            return messages, 0
    except Exception:  # noqa: BLE001 - routing probe must not break the request
        return messages, 0

    if not _model_declares_video_read(provider):
        # Uploading here would spend the owner's quota to send a reference the
        # model has no tool to read. Leaving the part untouched lets the
        # formatter keep its metadata block instead.
        logger.info(
            "[OpenAI] Model %s does not declare video_read; not uploading video attachments",
            getattr(provider, "model", "unknown"),
        )
        return messages, 0

    updated_messages: list[Any] = []
    uploaded = 0
    changed = False
    for message in messages:
        updated, count = await _materialize_message_videos(provider, message)
        updated_messages.append(updated)
        uploaded += count
        changed = changed or count > 0
    return (updated_messages if changed else messages), uploaded


def _part_is_hosted_video(part: dict[str, Any]) -> bool:
    """A hosted video reference is a video part carrying a file id."""
    file_id = part.get("file_id")
    if not isinstance(file_id, str) or not file_id.strip():
        return False
    if part.get("execution", "server") != "server":
        return False
    if part.get("type") in {"video", "video_url", "input_video_reference"}:
        return True
    mime_type = part.get("mime_type") or part.get("media_type") or part.get("mime")
    return part.get("type") == "inline_data" and str(mime_type).lower().startswith("video/")


def _messages_carry_video_reference(messages: Any) -> bool:
    if not isinstance(messages, list):
        return False
    for message in messages:
        role, content = _message_role_and_content(message)
        if role != "user" or not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and _part_is_hosted_video(part):
                return True
    return False


def video_read_allowed(provider: Any, kwargs: dict[str, Any], *, execution: str) -> bool:
    """Do not displace app tools; only client reads can coexist with them."""
    if kwargs.get("_suppress_media_tools") or not _model_declares_video_read(provider, execution=execution):
        return False
    for resolver in ("_resolve_conversation_handle", "_resolve_multi_agent_config"):
        resolve = getattr(provider, resolver, None)
        if callable(resolve) and resolve():
            return False
    for source in (kwargs, kwargs.get("extra_body")):
        if not isinstance(source, Mapping):
            continue
        if source.get("conversation") or source.get("multi_agent") or source.get("tool_choice") == "none":
            return False
        if execution == "client" and (source.get("background") or "input" in source and source is not kwargs):
            return False
        for tool in source.get("tools") or ():
            if not isinstance(tool, Mapping):
                return False
            if execution == "client":
                if tool.get("type") == "video_read" and tool.get("execution") != "client":
                    return False
                continue
            if tool.get("execution", "server") != "server":
                return False
            if tool.get("type") not in {"web_search", "file_search", "code_interpreter", "image_generation", "video_read"}:
                return False
    return True


def hosted_video_allowed(provider: Any, kwargs: dict[str, Any]) -> bool:
    return video_read_allowed(provider, kwargs, execution="server")


def _strip_video_tools(kwargs: dict[str, Any]) -> None:
    """Remove stale native declarations, never unrelated functions or shared config."""
    for key in (None, "extra_body"):
        source = kwargs if key is None else kwargs.get(key)
        if not isinstance(source, dict):
            continue
        tools = source.get("tools") or ()
        kept = [t for t in tools if not (isinstance(t, Mapping) and t.get("type") == "video_read")]
        choice = source.get("tool_choice")
        video_choice = isinstance(choice, Mapping) and choice.get("type") == "video_read"
        if len(kept) == len(tools) and not video_choice:
            continue
        if key is not None:
            source = kwargs[key] = dict(source)
        if len(kept) != len(tools):
            source["tools"] = kept
        if video_choice or (not kept and choice == "required"):
            source.pop("tool_choice", None)


def admit_video_read_tool(provider: Any, kwargs: dict[str, Any]) -> bool:
    """Add the hosted ``video_read`` tool when the request carries a reference.

    The reference and the tool are two halves of one contract: a reference
    without the tool cannot be read, and the tool without a reference is dead
    weight. Only the model's own ``supports`` declaration admits it, so a model
    that does not claim the capability never receives the tool.

    This must run *before* Responses tool normalization, because that step both
    validates the tool identity and hoists ``tools`` into ``extra_body`` for the
    SDK's lagging typed surface.
    """
    messages = kwargs.get("messages")
    if not _messages_carry_video_reference(messages):
        return False

    if not hosted_video_allowed(provider, kwargs):
        return False

    extra = kwargs.get("extra_body")
    target = kwargs
    if "tools" not in kwargs and isinstance(extra, dict) and "tools" in extra:
        target = kwargs["extra_body"] = dict(extra)
    existing = list(target.get("tools") or ())
    if any(isinstance(tool, Mapping) and tool.get("type") == "video_read" for tool in existing):
        return False
    target["tools"] = [*existing, dict(_HOSTED_TOOL)]
    logger.info("[OpenAI] Admitted video_read for a request carrying a hosted video reference")
    return True


async def prepare_video_request(provider: Any, kwargs: dict[str, Any]) -> int:
    """Upload video attachments and admit ``video_read`` before request assembly.

    Mutates ``kwargs`` in place and returns how many parts were rewritten to
    carry a hosted reference. A cached file id still rewrites its part, so the
    count is not a count of network uploads; both steps are idempotent, so a
    retry that reuses the same kwargs neither uploads the same clip twice nor
    duplicates the tool.
    """
    suppressed = kwargs.pop("_suppress_media_tools", False)
    if suppressed or not hosted_video_allowed(provider, kwargs):
        _strip_video_tools(kwargs)
        return 0
    messages, uploaded = await upload_video_attachments(provider, kwargs.get("messages"))
    if uploaded:
        kwargs["messages"] = messages
    if _messages_carry_video_reference(messages):
        admit_video_read_tool(provider, kwargs)
    elif "input" not in kwargs:
        _strip_video_tools(kwargs)
    return uploaded
