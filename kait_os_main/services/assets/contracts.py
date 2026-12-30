from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import mimetypes
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from kait_os_main.core.common.public_profile_images import profile_upload_url_suffix

SOURCE_KIND_ATTACHMENT_URL = "attachment_url"
SOURCE_KIND_RUNTIME_ASSET_URL = "runtime_asset_url"
SOURCE_KIND_FILES_URL = "files_url"
SOURCE_KIND_PROFILE_UPLOAD_URL = "profile_upload_url"
SOURCE_KIND_WORKSPACE_PATH = "workspace_path"
SOURCE_KIND_HTTP_URL = "http_url"
SOURCE_KIND_DATA_URL = "data_url"
INTERNAL_SOURCE_KIND_LOCAL_PATH = "local_path"

ASSET_URI_SCHEME = "assets://"
_ASSET_URI_RUNTIME_PREFIX = "runtime/"

PERSIST_MODE_REFERENCE_ONLY = "reference_only"
PERSIST_MODE_WORKSPACE_COPY = "workspace_copy"

ANALYSIS_PROFILE_NONE = "none"
ANALYSIS_PROFILE_BASIC = "basic"
ANALYSIS_PROFILE_PALETTE = "palette"
ANALYSIS_PROFILE_LAYOUT_GRID = "layout_grid"

DELIVERY_ABSOLUTE_URL = "absolute_url"
DELIVERY_SIGNED_URL = "signed_url"

ASSET_KIND_IMAGE = "image"
ASSET_KIND_AUDIO = "audio"
ASSET_KIND_VIDEO = "video"
ASSET_KIND_FILE = "file"

_RUNTIME_KIND_BY_ASSET_KIND = {
    ASSET_KIND_IMAGE: "image-search",
    ASSET_KIND_AUDIO: "audio-search",
    ASSET_KIND_VIDEO: "video-search",
}

DEFAULT_ASSET_IMPORT_SUBDIR = "assets/imported"
# Ordinary ingest/analyze/materialize calls remain bounded at 50 MiB by default.
MAX_ASSET_BYTES = 50 * 1024 * 1024
# Public delivery may carry larger packaged artifacts, but remains explicitly
# bounded because the current canonical access route materializes response bytes.
MAX_ASSET_DELIVERY_BYTES = 128 * 1024 * 1024
# Enforced on static SVG originals (including cached and bearer delivery).
STATIC_SVG_RESPONSE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; script-src 'none'; style-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; sandbox",
}
DEFAULT_DOWNLOAD_TIMEOUT_SECONDS = 30.0
DEFAULT_SIGNED_URL_EXPIRES_IN_SECONDS = 900

_ALLOWED_SOURCE_KINDS = frozenset(
    {
        SOURCE_KIND_ATTACHMENT_URL,
        SOURCE_KIND_RUNTIME_ASSET_URL,
        SOURCE_KIND_FILES_URL,
        SOURCE_KIND_PROFILE_UPLOAD_URL,
        SOURCE_KIND_WORKSPACE_PATH,
        SOURCE_KIND_HTTP_URL,
        SOURCE_KIND_DATA_URL,
        INTERNAL_SOURCE_KIND_LOCAL_PATH,
    }
)
_ALLOWED_PERSIST_MODES = frozenset({PERSIST_MODE_REFERENCE_ONLY, PERSIST_MODE_WORKSPACE_COPY})
_ALLOWED_ANALYSIS_PROFILES = frozenset(
    {
        ANALYSIS_PROFILE_NONE,
        ANALYSIS_PROFILE_BASIC,
        ANALYSIS_PROFILE_PALETTE,
        ANALYSIS_PROFILE_LAYOUT_GRID,
    }
)
_ALLOWED_DELIVERY_TYPES = frozenset({DELIVERY_ABSOLUTE_URL, DELIVERY_SIGNED_URL})
_RUNTIME_ASSET_URL_RE = re.compile(r"^/api/v1/(?P<kind>image|audio|video)-search/assets/(?P<id>[A-Za-z0-9_-]+)$")

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff"}
_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".webm"}
_VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpeg", ".mpg"}

_MIME_EXTENSION_OVERRIDES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/mpeg": ".mpeg",
}


class AssetContractError(ValueError):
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
        self.detail = detail or {}
        self.status_code = status_code


@dataclass(slots=True)
class ResolvedAssetSource:
    source_kind: str
    source_value: str
    asset_kind: str
    reference_kind: str
    payload_bytes: bytes
    mime_type: str
    filename: str
    byte_size: int
    content_hash: str
    canonical_url: str | None = None
    resolved_source: str | None = None
    extension: str | None = None
    source_key: str | None = None
    local_path: str | None = None
    workspace_path: str | None = None
    asset_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def asset_payload(self) -> dict[str, Any]:
        payload = {
            "asset_kind": self.asset_kind,
            "reference_kind": self.reference_kind,
            "mime_type": self.mime_type,
            "filename": self.filename,
            "byte_size": self.byte_size,
            "content_hash": self.content_hash,
        }
        suffix = Path(str(self.filename or "")).suffix.lower()
        if suffix:
            payload["extension"] = suffix.lstrip(".")
        if self.canonical_url:
            payload["canonical_url"] = self.canonical_url
            asset_uri = canonical_url_to_asset_uri(self.canonical_url)
            if asset_uri:
                payload["uri"] = asset_uri
        if self.workspace_path and not self.canonical_url:
            payload["workspace_path"] = self.workspace_path
        if self.asset_id:
            payload["asset_id"] = self.asset_id
        return payload


def parse_source_descriptor_compat(source: Any) -> tuple[str, str | None, str | None]:
    """Classify source input as plain, exact descriptor, or invalid descriptor."""
    parsed: Any
    if isinstance(source, dict):
        parsed = source
    elif isinstance(source, str):
        raw = source.strip()
        if not raw.startswith("{"):
            return "plain", None, raw or None
        try:
            parsed = json.loads(raw)
        except Exception:
            return "invalid", None, None
    else:
        return "invalid", None, None

    if not isinstance(parsed, dict) or set(parsed) - {"kind", "value"} or "value" not in parsed:
        return "invalid", None, None
    raw_value = parsed.get("value")
    raw_kind = parsed.get("kind")
    if not isinstance(raw_value, str) or not raw_value.strip():
        return "invalid", None, None
    if raw_kind is not None and not isinstance(raw_kind, str):
        return "invalid", None, None
    return "descriptor", str(raw_kind or "").strip().lower() or None, raw_value.strip()


def infer_asset_source_kind(value: str) -> str:
    """Canonical side-effect-free classifier shared by service and policy admission."""
    raw = str(value or "").strip()
    lowered = raw.lower()
    if lowered.startswith(ASSET_URI_SCHEME):
        parsed = parse_asset_uri(raw)
        if parsed is None:
            raise AssetContractError("Unsupported asset URI", error_code="invalid_source", detail={"value": raw})
        return parsed[0]
    if lowered.startswith("data:"):
        return SOURCE_KIND_DATA_URL
    if lowered.startswith("runtime-asset://"):
        return SOURCE_KIND_RUNTIME_ASSET_URL
    parsed_url = urlparse(raw)
    if parsed_url.scheme in {"http", "https"} and parsed_url.netloc:
        public_path = parsed_url.path
        if public_path.startswith("/files/attachments/"):
            return SOURCE_KIND_ATTACHMENT_URL
        if public_path.startswith("/files/"):
            return SOURCE_KIND_FILES_URL
        if parse_runtime_asset_url(public_path) is not None:
            return SOURCE_KIND_RUNTIME_ASSET_URL
        return SOURCE_KIND_HTTP_URL
    if profile_upload_url_suffix(raw) is not None:
        return SOURCE_KIND_PROFILE_UPLOAD_URL
    if raw.startswith("/files/attachments/"):
        return SOURCE_KIND_ATTACHMENT_URL
    if raw.startswith("/files/"):
        return SOURCE_KIND_FILES_URL
    if parse_runtime_asset_url(raw) is not None:
        return SOURCE_KIND_RUNTIME_ASSET_URL
    return SOURCE_KIND_WORKSPACE_PATH


def canonical_sha256(payload_bytes: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload_bytes).hexdigest()}"


def ensure_source_kind(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in _ALLOWED_SOURCE_KINDS:
        raise AssetContractError(
            f"Unsupported source.kind: {value}",
            error_code="invalid_source_kind",
            detail={"source_kind": value},
        )
    return normalized


def ensure_persist_mode(value: str | None) -> str:
    normalized = str(value or PERSIST_MODE_REFERENCE_ONLY).strip().lower()
    if normalized not in _ALLOWED_PERSIST_MODES:
        raise AssetContractError(
            f"Unsupported persist_mode: {value}",
            error_code="invalid_persist_mode",
            detail={"persist_mode": value},
        )
    return normalized


def ensure_analysis_profile(value: str | None) -> str:
    normalized = str(value or ANALYSIS_PROFILE_NONE).strip().lower()
    if normalized not in _ALLOWED_ANALYSIS_PROFILES:
        raise AssetContractError(
            f"Unsupported analysis_profile: {value}",
            error_code="invalid_analysis_profile",
            detail={"analysis_profile": value},
        )
    return normalized


def ensure_analysis_profiles(values: list[str] | tuple[str, ...]) -> list[str]:
    normalized: list[str] = []
    for value in values:
        profile = ensure_analysis_profile(value)
        if profile == ANALYSIS_PROFILE_NONE:
            continue
        if profile not in normalized:
            normalized.append(profile)
    if not normalized:
        raise AssetContractError(
            "profiles must contain at least one supported analysis profile",
            error_code="invalid_profiles",
        )
    return normalized


def ensure_delivery_type(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in _ALLOWED_DELIVERY_TYPES:
        raise AssetContractError(
            f"Unsupported delivery: {value}",
            error_code="unsupported_delivery",
            detail={"delivery": value},
        )
    return normalized


def extension_from_mime_type(mime_type: str | None, *, asset_kind: str) -> str:
    normalized_mime = str(mime_type or "").strip().lower()
    if normalized_mime in _MIME_EXTENSION_OVERRIDES:
        return _MIME_EXTENSION_OVERRIDES[normalized_mime]

    guessed = mimetypes.guess_extension(normalized_mime) if normalized_mime else None
    if isinstance(guessed, str) and guessed:
        return {".jpe": ".jpg", ".jpeg": ".jpg", ".oga": ".ogg"}.get(guessed, guessed)

    if asset_kind == ASSET_KIND_IMAGE:
        return ".png"
    if asset_kind == ASSET_KIND_AUDIO:
        return ".mp3"
    if asset_kind == ASSET_KIND_VIDEO:
        return ".mp4"
    return ".bin"


def infer_asset_kind(*, mime_type: str | None, source_hint: str | None = None) -> str:
    normalized_mime = str(mime_type or "").strip().lower()
    if normalized_mime.startswith("image/"):
        return ASSET_KIND_IMAGE
    if normalized_mime.startswith("audio/"):
        return ASSET_KIND_AUDIO
    if normalized_mime.startswith("video/"):
        return ASSET_KIND_VIDEO

    suffix = Path(str(source_hint or "")).suffix.lower()
    if suffix in _IMAGE_SUFFIXES:
        return ASSET_KIND_IMAGE
    if suffix in _AUDIO_SUFFIXES:
        return ASSET_KIND_AUDIO
    if suffix in _VIDEO_SUFFIXES:
        return ASSET_KIND_VIDEO
    return ASSET_KIND_FILE


def normalize_mime_type(value: str | None, *, fallback_source: str | None = None, asset_kind: str | None = None) -> str:
    normalized = str(value or "").split(";", 1)[0].strip().lower()
    if normalized:
        return normalized

    guessed = mimetypes.guess_type(str(fallback_source or ""))[0]
    if isinstance(guessed, str) and guessed:
        return guessed.lower()

    kind = asset_kind or infer_asset_kind(mime_type=None, source_hint=fallback_source)
    if kind == ASSET_KIND_IMAGE:
        return "image/png"
    if kind == ASSET_KIND_AUDIO:
        return "audio/mpeg"
    if kind == ASSET_KIND_VIDEO:
        return "video/mp4"
    return "application/octet-stream"


def parse_runtime_asset_url(value: str) -> tuple[str, str, str] | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    path = parsed.path or raw.split("?", 1)[0].split("#", 1)[0]
    match = _RUNTIME_ASSET_URL_RE.match(path)
    if not match:
        return None
    return match.group("kind"), match.group("id"), path


def parse_asset_uri(value: str) -> tuple[str, str] | None:
    raw = str(value or "").strip()
    if not raw.lower().startswith(ASSET_URI_SCHEME):
        return None

    remainder = raw[len(ASSET_URI_SCHEME) :].lstrip("/")
    if not remainder:
        raise AssetContractError(
            "Asset URI is missing a target path",
            error_code="invalid_source",
            detail={"value": value},
        )

    if remainder.startswith(_ASSET_URI_RUNTIME_PREFIX):
        runtime_parts = [part for part in remainder.split("/") if part]
        if len(runtime_parts) != 3 or runtime_parts[1] not in {ASSET_KIND_IMAGE, ASSET_KIND_AUDIO, ASSET_KIND_VIDEO}:
            raise AssetContractError(
                "Unsupported asset runtime URI",
                error_code="invalid_source",
                detail={"value": value},
            )
        runtime_kind = runtime_parts[1]
        asset_id = runtime_parts[2]
        provider_segment = _RUNTIME_KIND_BY_ASSET_KIND[runtime_kind]
        return SOURCE_KIND_RUNTIME_ASSET_URL, f"/api/v1/{provider_segment}/assets/{asset_id}"

    key = normalize_relative_files_key(remainder)
    if key.startswith("attachments/"):
        return SOURCE_KIND_ATTACHMENT_URL, f"/files/{key}"
    return SOURCE_KIND_FILES_URL, f"/files/{key}"


def canonical_url_to_asset_uri(canonical_url: str | None) -> str | None:
    raw = str(canonical_url or "").strip()
    if not raw:
        return None

    public_path = normalize_public_url_path(raw)
    runtime_ref = parse_runtime_asset_url(public_path)
    if runtime_ref is not None:
        asset_kind, asset_id, _canonical = runtime_ref
        return f"{ASSET_URI_SCHEME}runtime/{asset_kind}/{asset_id}"
    if public_path.startswith("/files/"):
        key = normalize_relative_files_key(public_path[len("/files/") :])
        return f"{ASSET_URI_SCHEME}{key}"
    return None


def normalize_relative_files_key(value: str, *, expected_prefix: str | None = None) -> str:
    normalized = str(value or "").strip().replace("\\", "/")
    normalized = normalized.lstrip("/")
    parts = [part for part in normalized.split("/") if part]
    if not parts or "." in parts or ".." in parts:
        raise AssetContractError(
            "Invalid files path",
            error_code="invalid_source",
            detail={"value": value},
        )

    key = "/".join(parts)
    if expected_prefix and not key.startswith(expected_prefix.rstrip("/") + "/") and key != expected_prefix.rstrip("/"):
        raise AssetContractError(
            f"Expected files path under '{expected_prefix}'",
            error_code="invalid_source",
            detail={"value": value, "expected_prefix": expected_prefix},
        )
    return key


def normalize_public_url_path(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise AssetContractError("source.value is required", error_code="invalid_source")
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        path = parsed.path or ""
    else:
        path = raw.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith("/"):
        path = f"/{path}"
    return path


def guess_filename(
    *,
    source_value: str,
    mime_type: str | None,
    asset_kind: str,
    source_kind: str | None = None,
) -> str:
    normalized_source_kind = str(source_kind or "").strip().lower()
    if normalized_source_kind == SOURCE_KIND_DATA_URL or str(source_value or "").strip().startswith("data:"):
        extension = extension_from_mime_type(mime_type, asset_kind=asset_kind)
        return f"asset{extension}"

    parsed = urlparse(str(source_value or ""))
    candidates = [parsed.path, str(source_value or "")]
    for candidate in candidates:
        name = Path(candidate).name
        if name and name not in {"/", ".", ".."}:
            return name
    extension = extension_from_mime_type(mime_type, asset_kind=asset_kind)
    return f"asset{extension}"


def format_aspect_ratio(width: int | None, height: int | None) -> str | None:
    if not width or not height:
        return None
    from math import gcd

    divisor = gcd(width, height)
    if divisor <= 0:
        return None
    return f"{width // divisor}:{height // divisor}"


__all__ = [
    "ANALYSIS_PROFILE_BASIC",
    "ANALYSIS_PROFILE_LAYOUT_GRID",
    "ANALYSIS_PROFILE_NONE",
    "ANALYSIS_PROFILE_PALETTE",
    "ASSET_KIND_AUDIO",
    "ASSET_KIND_FILE",
    "ASSET_KIND_IMAGE",
    "ASSET_KIND_VIDEO",
    "AssetContractError",
    "ASSET_URI_SCHEME",
    "DEFAULT_ASSET_IMPORT_SUBDIR",
    "DEFAULT_DOWNLOAD_TIMEOUT_SECONDS",
    "DEFAULT_SIGNED_URL_EXPIRES_IN_SECONDS",
    "DELIVERY_ABSOLUTE_URL",
    "DELIVERY_SIGNED_URL",
    "INTERNAL_SOURCE_KIND_LOCAL_PATH",
    "MAX_ASSET_BYTES",
    "MAX_ASSET_DELIVERY_BYTES",
    "PERSIST_MODE_REFERENCE_ONLY",
    "PERSIST_MODE_WORKSPACE_COPY",
    "ResolvedAssetSource",
    "SOURCE_KIND_ATTACHMENT_URL",
    "SOURCE_KIND_DATA_URL",
    "SOURCE_KIND_FILES_URL",
    "SOURCE_KIND_PROFILE_UPLOAD_URL",
    "SOURCE_KIND_HTTP_URL",
    "SOURCE_KIND_RUNTIME_ASSET_URL",
    "SOURCE_KIND_WORKSPACE_PATH",
    "canonical_sha256",
    "ensure_analysis_profile",
    "ensure_analysis_profiles",
    "ensure_delivery_type",
    "ensure_persist_mode",
    "ensure_source_kind",
    "extension_from_mime_type",
    "format_aspect_ratio",
    "guess_filename",
    "infer_asset_kind",
    "normalize_mime_type",
    "normalize_public_url_path",
    "normalize_relative_files_key",
    "canonical_url_to_asset_uri",
    "parse_asset_uri",
    "parse_runtime_asset_url",
]
