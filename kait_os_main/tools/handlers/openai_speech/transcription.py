"""OpenAI ``gpt-transcribe`` STT core for the ``openai_speech`` tool family.

This module owns exactly one seam: admit a caller-supplied GENERATE source as a
user-owned managed audio object, hand its bytes to the existing STT Direct
provider, and return the normalized transcript.

It deliberately does not own credential/env resolution, the tool schema, the
UTCP manual or the handler surface; those belong to the parent handler package.

Ownership reused rather than re-implemented:
- managed upload ACL: ``core.common.handlers.attachment.read_owned_attachment``
- managed asset resolution: ``services.assets.source_resolver.resolve_source``
- managed asset ownership: ``services.assets.access_control.assert_asset_owner_access_allowed``
- provider request shaping: ``core.stt_direct.providers.generic.provider``

Official contract (developers.openai.com/api/docs/guides/speech-to-text.md):
``POST https://api.openai.com/v1/audio/transcriptions`` with ``model=gpt-transcribe``
returns ``{"text": ..., "languages": [{"code": ...}]}``; files are limited to
25 MB; ``gpt-transcribe`` takes the ``languages`` list and must not also receive
the singular ``language`` field.

Accepted source shapes (all must resolve to audio the current user owns):
- ``/api/v1/audio-search/assets/{id}``  (AudioStorageService / TTS output URL)
- ``assets://audio/{id}``               (durable twin of the above)
- ``assets://runtime/audio/{id}``       (explicit runtime form)
- ``/files/attachments/{owner}/...``    (user upload slot)
- ``assets://attachments/{owner}/...``  (durable twin of the above)

``context`` may be a background context with ``db=None``; ownership is decided
from ``user_id`` plus the asset metadata, never from a database session.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

from kait_os_main.core.stt_direct.providers.generic.provider import GenericSTTProvider
from kait_os_main.services.assets.contracts import (
    ASSET_KIND_AUDIO,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    extension_from_mime_type,
    infer_asset_kind,
    normalize_public_url_path,
    parse_asset_uri,
    parse_runtime_asset_url,
)

logger = logging.getLogger(__name__)

PROVIDER = "openai"
MODEL = "gpt-transcribe"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
TRANSCRIPTIONS_PATH = "/audio/transcriptions"

# The provider's own documented per-file upload limit for
# /v1/audio/transcriptions. This is the single admission bound; KAIT does not
# invent a second, smaller policy on top of it.
MAX_UPLOAD_BYTES = 25_000_000

_ATTACHMENT_PREFIX = "/files/attachments/"
_AUDIO_ASSET_URI_PREFIX = "assets://audio/"
_AUDIO_RUNTIME_URI_PREFIX = "assets://runtime/audio/"
_AUDIO_RUNTIME_PATH_PREFIX = "/api/v1/audio-search/assets/"
_ASSET_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
# ISO 639-1 (ko, en) plus the documented region/script subtag forms (en-US, zh-hk).
# The API rejects unsupported or incorrectly formatted codes; fail locally with a
# stable code instead of forwarding a malformed hint and surfacing a provider error.
_LANGUAGE_CODE_RE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
# gpt-transcribe takes a `languages` list, so a single hint carries one code.
_MAX_LANGUAGE_HINT_LENGTH = 35

# A GENERATE source carries role/target_type for routing. Audio has no mask,
# style or conditioning channel, so those are rejected instead of ignored.
_ACCEPTED_ROLES = frozenset({"", "primary", "reference"})
_ACCEPTED_TARGET_TYPES = frozenset({"", "auto", "audio"})


class OpenAISpeechTranscriptionError(ValueError):
    """Fail-closed transcription boundary error.

    ``error_code`` is the stable contract surfaced to the tool caller; the
    message never carries a user filename, credential or transcript content.
    """

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        detail: dict[str, Any] | None = None,
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.detail = dict(detail or {})
        self.status_code = status_code


def _fail(
    error_code: str,
    message: str,
    *,
    detail: dict[str, Any] | None = None,
    status_code: int = 400,
) -> None:
    raise OpenAISpeechTranscriptionError(
        message,
        error_code=error_code,
        detail=detail,
        status_code=status_code,
    )


def _owner_user_id(context: dict[str, Any] | None) -> Any | None:
    """Resolve the executing user the same way the asset ACL owners do."""
    if not isinstance(context, dict):
        return None
    for key in ("user_id", "owner_user_id", "current_user_id", "account_id"):
        value = context.get(key)
        if value not in (None, ""):
            return value
    user = context.get("user")
    if isinstance(user, dict):
        return user.get("user_id") or user.get("id")
    if user is not None:
        return getattr(user, "user_id", None) or getattr(user, "id", None)
    return None


def _audio_asset_id(value: str) -> str | None:
    """Return the audio asset id for any admitted audio-asset locator shape."""
    raw = str(value or "").strip()
    lowered = raw.lower()
    for prefix in (_AUDIO_RUNTIME_URI_PREFIX, _AUDIO_ASSET_URI_PREFIX):
        if lowered.startswith(prefix):
            candidate = raw[len(prefix) :].strip().strip("/")
            return candidate if _ASSET_ID_RE.fullmatch(candidate) else ""
    path = normalize_public_url_path(raw)
    if path.startswith(_AUDIO_RUNTIME_PATH_PREFIX):
        candidate = path[len(_AUDIO_RUNTIME_PATH_PREFIX) :].strip("/")
        return candidate if _ASSET_ID_RE.fullmatch(candidate) else ""
    return None


def _classify(value: str) -> tuple[str, str]:
    """Classify a source value into one of the admitted managed shapes."""
    lowered = value.lower()
    if lowered.startswith("data:"):
        _fail(
            "unsupported_source_kind",
            "inline data URLs are not accepted; reference a managed audio asset",
            detail={"kind": "data_url"},
        )
    if lowered.startswith(("http://", "https://")):
        _fail(
            "unsupported_source_kind",
            "external URLs are not accepted; reference a managed audio asset",
            detail={"kind": "http_url"},
        )

    audio_id = _audio_asset_id(value)
    if audio_id == "":
        _fail(
            "invalid_source",
            "the audio asset reference does not carry a valid asset id",
            detail={"kind": "audio_asset"},
        )
    if audio_id is not None:
        return SOURCE_KIND_RUNTIME_ASSET_URL, _AUDIO_RUNTIME_PATH_PREFIX + audio_id

    path = normalize_public_url_path(value)
    runtime = parse_runtime_asset_url(path)
    if runtime is not None:
        # A runtime image/video reference is a real, addressable asset the caller
        # named; report the type mismatch instead of pretending it is unmanaged.
        _fail(
            "unsupported_media_type",
            "source must be an audio asset reference",
            detail={"asset_kind": runtime[0]},
            status_code=415,
        )
    if path.startswith(_ATTACHMENT_PREFIX):
        return SOURCE_KIND_ATTACHMENT_URL, path
    if path.startswith("/files/"):
        # Managed but not in the user-owned upload namespace. Reported as an
        # ownership rejection by _read_source rather than silently dropped.
        return SOURCE_KIND_FILES_URL, path
    _fail(
        "unsupported_source_kind",
        "source.value must be an owned upload (/files/attachments/...) or an audio asset reference",
        detail={"kind": "unmanaged_path"},
    )


def validate_audio_source(source: Any) -> tuple[str, str]:
    """Return ``(source_kind, canonical_value)`` for an admitted audio source."""
    if not isinstance(source, dict):
        _fail("invalid_source", "source must be a GENERATE source object with kind and value")

    if source.keys() - {"kind", "value", "role", "target_type"}:
        _fail("invalid_source", "unexpected audio source fields")
    role = str(source.get("role") or "").strip().lower()
    target_type = str(source.get("target_type") or "").strip().lower()
    if role not in _ACCEPTED_ROLES:
        _fail(
            "unsupported_source_role",
            "source.role has no audio meaning; use primary or reference",
            detail={"role": role},
        )
    if target_type not in _ACCEPTED_TARGET_TYPES:
        _fail(
            "unsupported_target_type",
            "source.target_type is not audio",
            detail={"target_type": target_type},
        )

    raw_value = source.get("value")
    if not isinstance(raw_value, str) or not raw_value.strip():
        _fail("invalid_source", "source.value is required")
    value = raw_value.strip()
    explicit_kind = str(source.get("kind") or "").strip().lower()

    if value.lower().startswith("assets://"):
        audio_id = _audio_asset_id(value)
        if audio_id is not None:
            kind, canonical = _classify(value)
        else:
            try:
                parsed = parse_asset_uri(value)
            except Exception as exc:
                _fail(
                    "invalid_source",
                    "source.value is not a supported asset URI",
                    detail={"error_type": type(exc).__name__},
                )
            if parsed is None:
                _fail("invalid_source", "source.value is not a supported asset URI")
            kind, canonical = parsed
    else:
        kind, canonical = _classify(value)

    if kind == SOURCE_KIND_FILES_URL and canonical.startswith(_ATTACHMENT_PREFIX):
        kind = SOURCE_KIND_ATTACHMENT_URL
    if explicit_kind == SOURCE_KIND_FILES_URL and kind == SOURCE_KIND_ATTACHMENT_URL:
        explicit_kind = SOURCE_KIND_ATTACHMENT_URL
    if explicit_kind and explicit_kind != kind:
        _fail(
            "invalid_source",
            "source.kind does not describe source.value",
            detail={"kind": explicit_kind, "resolved_kind": kind},
        )
    if kind not in {SOURCE_KIND_RUNTIME_ASSET_URL, SOURCE_KIND_ATTACHMENT_URL}:
        _fail("unowned_source", "only owned recordings can be transcribed", status_code=403)
    return kind, canonical


def _audio_suffix(name: str) -> str:
    return Path(str(name or "")).suffix.lower().lstrip(".")


async def _read_owned_upload(public_path: str, context: dict[str, Any] | None) -> tuple[bytes, str]:
    """Read a managed user upload through the existing upload ACL owner."""
    from kait_os_main.core.common.handlers.attachment import (
        OwnedAttachmentTooLargeError,
        read_owned_attachment,
    )

    owner = _owner_user_id(context)
    if owner in (None, ""):
        _fail(
            "owner_context_required",
            "an owner user context is required to read a managed upload",
            status_code=403,
        )

    name = public_path[len(_ATTACHMENT_PREFIX) :]
    asset_kind = infer_asset_kind(mime_type=None, source_hint=name)
    if asset_kind != ASSET_KIND_AUDIO:
        _fail(
            "unsupported_media_type",
            "source is not an audio upload",
            detail={"asset_kind": asset_kind},
            status_code=415,
        )

    try:
        payload = await asyncio.to_thread(
            read_owned_attachment,
            public_path,
            user_id=owner,
            max_bytes=MAX_UPLOAD_BYTES,
            report_oversize=True,
        )
    except OwnedAttachmentTooLargeError as exc:
        _fail(
            "audio_too_large",
            f"audio is {exc.byte_size} bytes; the transcription upload limit is {MAX_UPLOAD_BYTES} bytes",
            detail={"byte_size": exc.byte_size, "max_bytes": MAX_UPLOAD_BYTES},
            status_code=413,
        )

    if not payload:
        # Not found, not owned, or not an admitted upload slot. One code keeps
        # another user's file existence unobservable.
        _fail(
            "source_unavailable",
            "the managed upload is not readable as an owned upload",
            detail={"kind": "attachment"},
            status_code=404,
        )
    return payload, _audio_suffix(name)


def _asset_error_code(exc: Any) -> str:
    code = str(getattr(exc, "error_code", "") or "").strip()
    return {
        "asset_too_large": "audio_too_large",
        "asset_not_found": "source_unavailable",
        "path_not_found": "source_unavailable",
        "asset_owner_forbidden": "source_forbidden",
        "asset_ai_scope_forbidden": "source_forbidden",
        "asset_owner_context_required": "owner_context_required",
    }.get(code, code or "invalid_source")


async def _read_runtime_audio(public_path: str, context: dict[str, Any] | None) -> tuple[bytes, str]:
    """Read a managed audio asset and prove ownership through the asset ACL owner."""
    from kait_os_main.services.assets.access_control import assert_asset_owner_access_allowed
    from kait_os_main.services.assets.contracts import AssetContractError
    from kait_os_main.services.assets.source_resolver import resolve_source

    runtime = parse_runtime_asset_url(public_path)
    if runtime is None or runtime[0] != ASSET_KIND_AUDIO:
        _fail(
            "unsupported_media_type",
            "source must be an audio asset reference",
            detail={"asset_kind": runtime[0] if runtime else None},
            status_code=415,
        )

    try:
        resolved = await resolve_source(
            source_kind=SOURCE_KIND_RUNTIME_ASSET_URL,
            source_value=public_path,
            context=context,
            max_bytes=MAX_UPLOAD_BYTES,
            require_owned_audio=True,
        )
    except AssetContractError as exc:
        _fail(
            _asset_error_code(exc),
            "the managed audio asset could not be read",
            status_code=int(getattr(exc, "status_code", 400) or 400),
        )

    try:
        # Recheck the result at egress even if the resolver is substituted.
        assert_asset_owner_access_allowed(
            canonical_url=public_path,
            asset_metadata=resolved.metadata,
            context=context,
            require_owner=True,
        )
    except AssetContractError as exc:
        _fail(
            _asset_error_code(exc),
            "the audio asset does not belong to the current user",
            detail={"kind": "runtime_asset"},
            status_code=int(getattr(exc, "status_code", 403) or 403),
        )

    if resolved.asset_kind != ASSET_KIND_AUDIO:
        _fail(
            "unsupported_media_type",
            "source is not audio",
            detail={"asset_kind": resolved.asset_kind},
            status_code=415,
        )
    if not resolved.payload_bytes:
        _fail("source_unavailable", "the audio asset has no readable payload", status_code=404)

    suffix = _audio_suffix(resolved.filename)
    if not suffix:
        suffix = extension_from_mime_type(resolved.mime_type, asset_kind=ASSET_KIND_AUDIO).lstrip(".")
    return resolved.payload_bytes, suffix


async def _read_source(
    kind: str,
    value: str,
    context: dict[str, Any] | None,
) -> tuple[bytes, str]:
    if kind == SOURCE_KIND_ATTACHMENT_URL:
        return await _read_owned_upload(value, context)
    if kind == SOURCE_KIND_RUNTIME_ASSET_URL:
        return await _read_runtime_audio(value, context)
    _fail(
        "unowned_source",
        "only owned uploads (/files/attachments/<owner>/...) and owned audio assets are accepted; "
        "this managed path is not in a user-owned namespace",
        detail={"kind": kind},
        status_code=403,
    )


def _normalize_language(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) > _MAX_LANGUAGE_HINT_LENGTH or not _LANGUAGE_CODE_RE.fullmatch(text):
        _fail(
            "invalid_language",
            "language must be one language code such as 'ko', 'en-US' or 'zh-hk' (use languages for several)",
            detail={"field": "language"},
        )
    return text


async def _transcribe(
    payload: bytes,
    *,
    api_key: str,
    suffix: str,
    language: str | None,
) -> Any:
    provider = GenericSTTProvider(
        api_key=api_key,
        base_url=DEFAULT_BASE_URL,
        model=MODEL,
    )
    try:
        return await provider.transcribe(
            payload,
            audio_format=suffix,
            task="transcription",
            response_format="json",
            language=language,
        )
    except Exception as exc:
        # Never surface the upstream body: it can quote request metadata and the
        # caller only needs a stable, secret-free failure contract.
        logger.warning(
            "[OpenAISpeech] gpt-transcribe request failed (model=%s, error_type=%s)",
            MODEL,
            type(exc).__name__,
        )
        _fail(
            "provider_rejected",
            "the transcription provider rejected the request",
            detail={"error_type": type(exc).__name__},
            status_code=502,
        )
    finally:
        await provider.aclose()


def _normalize_languages(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        _fail(
            "invalid_provider_response",
            "the provider returned a malformed languages field",
            status_code=502,
        )
    languages: list[dict[str, str]] = []
    for item in value:
        code = item.get("code") if isinstance(item, dict) else getattr(item, "code", None)
        if not isinstance(code, str) or not code.strip():
            _fail(
                "invalid_provider_response",
                "the provider returned a malformed language entry",
                status_code=502,
            )
        languages.append({"code": code.strip()})
    return languages


def _normalize_result(result: Any) -> dict[str, Any]:
    text = getattr(result, "text", None)
    if not isinstance(text, str):
        _fail(
            "invalid_provider_response",
            "the provider returned no transcript text",
            status_code=502,
        )

    payload: dict[str, Any] = {"text": text}
    raw = getattr(result, "raw_response", None)
    reported = False
    languages_value: Any = None
    if isinstance(raw, dict) and "languages" in raw:
        languages_value = raw.get("languages")
        reported = True
    else:
        # Older/newer SDK builds may expose `languages` as a typed field that the
        # dumped payload does not carry; read both rather than lose the value.
        attribute = getattr(result, "languages", None)
        if attribute is not None:
            languages_value = attribute
            reported = True
    if reported:
        # Present-but-empty is the provider's "no reliable prediction" answer and
        # stays distinguishable from "not reported".
        payload["languages"] = _normalize_languages(languages_value)
    return payload


async def transcribe_audio(
    *,
    api_key: str,
    source: dict,
    context: dict,
    language: str = "",
) -> dict[str, Any]:
    """Transcribe one user-owned managed audio source with ``gpt-transcribe``.

    Returns ``{"text": str, "languages": [{"code": str}]?}``. ``languages`` is
    omitted when the provider did not report it. Every rejection raises
    :class:`OpenAISpeechTranscriptionError` with a stable ``error_code``.
    """
    key = str(api_key or "").strip()
    if not key:
        _fail("missing_api_key", "an OpenAI API key is required", status_code=401)

    kind, value = validate_audio_source(source)
    resolved_language = _normalize_language(language)
    payload, suffix = await _read_source(kind, value, context)
    if suffix not in {"flac", "mp3", "mp4", "mpeg", "mpga", "m4a", "ogg", "wav", "webm"}:
        _fail("unsupported_media_type", "unsupported recording format", status_code=415)

    result = await _transcribe(
        payload,
        api_key=key,
        suffix=suffix,
        language=resolved_language,
    )
    return _normalize_result(result)


__all__ = [
    "DEFAULT_BASE_URL",
    "MAX_UPLOAD_BYTES",
    "MODEL",
    "OpenAISpeechTranscriptionError",
    "PROVIDER",
    "TRANSCRIPTIONS_PATH",
    "transcribe_audio",
    "validate_audio_source",
]
