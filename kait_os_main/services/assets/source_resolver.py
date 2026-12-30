from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote, unquote_to_bytes, urljoin, urlparse

import httpx

from kait_os_main.core.common.network_url_safety import (
    PublicNetworkAddressError,
    PublicNetworkAsyncHTTPTransport,
    validate_public_http_url,
)
from kait_os_main.core.common.public_profile_images import (
    CANONICAL_ASSETS_PREFIX,
    PublicProfileImageTooLarge,
    parse_profile_upload_url,
    read_public_profile_image,
)
from kait_os_main.core.common.sensitive_file_source import is_sensitive_upload_source
from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.config import config as app_config
from kait_os_main.core.filesystem import FileService
from kait_os_main.modules.audio_manager.services.storage import StorageService as AudioStorageService
from kait_os_main.modules.image_manager.services.storage import StorageService as ImageStorageService
from kait_os_main.modules.video_manager.services.storage import StorageService as VideoStorageService
from kait_os_main.services.system.storage_factory import get_storage_router

from .access_control import assert_asset_owner_access_allowed
from .contracts import (
    ASSET_KIND_AUDIO,
    ASSET_KIND_IMAGE,
    ASSET_URI_SCHEME,
    DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
    MAX_ASSET_BYTES,
    MAX_ASSET_DELIVERY_BYTES,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_DATA_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_HTTP_URL,
    SOURCE_KIND_PROFILE_UPLOAD_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    SOURCE_KIND_WORKSPACE_PATH,
    AssetContractError,
    ResolvedAssetSource,
    canonical_sha256,
    guess_filename,
    infer_asset_kind,
    normalize_mime_type,
    normalize_public_url_path,
    normalize_relative_files_key,
    parse_runtime_asset_url,
)

_DEFAULT_WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}
_WIKIMEDIA_RETRY_HEADERS = {**_DEFAULT_WEB_HEADERS, "Referer": "https://commons.wikimedia.org/"}
_WINDOWS_DRIVE_PREFIX = tuple(f"{chr(code)}:" for code in range(ord("A"), ord("Z") + 1))
_MAX_REMOTE_REDIRECTS = 5
_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}


def _decode_base64_payload(payload: str) -> bytes:
    compact = "".join(str(payload or "").split())
    if not compact:
        raise AssetContractError("Empty base64 payload", error_code="invalid_source")
    missing_padding = len(compact) % 4
    if missing_padding:
        compact += "=" * (4 - missing_padding)
    try:
        return base64.b64decode(compact, validate=False)
    except Exception as exc:
        raise AssetContractError("Invalid base64 payload", error_code="invalid_source") from exc


def _estimate_percent_decoded_bytes(payload: str) -> int:
    total = 0
    index = 0
    while index < len(payload):
        if payload[index] == "%" and index + 2 < len(payload):
            pair = payload[index + 1 : index + 3]
            if all(char in "0123456789abcdefABCDEF" for char in pair):
                total += 1
                index += 3
                continue
        total += len(payload[index].encode("utf-8"))
        index += 1
    return total


def _estimate_base64_decoded_bytes(payload: str) -> int:
    compact = "".join(str(payload or "").split())
    padding = len(compact) - len(compact.rstrip("="))
    return max(0, ((len(compact) + 3) // 4) * 3 - min(padding, 2))


def _parse_data_url(value: str, *, max_bytes: int) -> tuple[str | None, bytes]:
    raw = str(value or "").strip()
    if not raw.startswith("data:"):
        raise AssetContractError("source.value must be a data URL", error_code="invalid_source")
    header, sep, payload = raw.partition(",")
    if not sep:
        raise AssetContractError("Malformed data URL", error_code="invalid_source")
    meta = header[5:]
    segments = [segment.strip() for segment in meta.split(";") if segment.strip()]
    mime_type = segments[0].lower() if segments and "/" in segments[0] else None
    is_base64 = "base64" in {segment.lower() for segment in segments[1:] if segment} or raw[: raw.find(",")].lower().endswith(";base64")
    estimated_bytes = (
        _estimate_base64_decoded_bytes(payload)
        if is_base64
        else _estimate_percent_decoded_bytes(payload)
    )
    if estimated_bytes > max_bytes:
        raise AssetContractError(
            f"Resolved asset exceeds max_bytes ({max_bytes})",
            error_code="asset_too_large",
            detail={"byte_size": estimated_bytes, "max_bytes": max_bytes},
        )
    if is_base64:
        return mime_type, _decode_base64_payload(payload)
    try:
        return mime_type, unquote_to_bytes(payload)
    except Exception as exc:
        raise AssetContractError("Invalid data URL payload", error_code="invalid_source") from exc


def _ensure_stat_within_max_bytes(stat: Any, *, max_allowed_bytes: int) -> int:
    byte_size = int(stat.get("size") or 0) if isinstance(stat, dict) else 0
    if byte_size > max_allowed_bytes:
        raise AssetContractError(
            f"Resolved asset exceeds max_bytes ({max_allowed_bytes})",
            error_code="asset_too_large",
            detail={"byte_size": byte_size, "max_bytes": max_allowed_bytes},
        )
    return byte_size


def _canonicalize_local_path(raw_path: str) -> Path:
    text = str(raw_path or "").replace("\x00", "").strip().strip("'\"")
    if not text:
        raise AssetContractError("source.value is required", error_code="invalid_source")

    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        text = unquote(parsed.path or "")
        if os.name == "nt" and len(text) >= 3 and text[0] == "/" and text[2] == ":":
            text = text[1:]

    if os.name != "nt" and text[:2] in _WINDOWS_DRIVE_PREFIX:
        drive = text[0].lower()
        rest = text[2:].replace("\\", "/").lstrip("/")
        text = f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    elif os.name != "nt" and "\\" in text:
        text = text.replace("\\", "/")

    return Path(text).expanduser()


def _is_wikimedia_host(source: str) -> bool:
    host = (urlparse(source).hostname or "").strip().lower()
    if not host:
        return False
    return host == "wikimedia.org" or host.endswith(".wikimedia.org")


def _coerce_timeout_seconds(raw_value: Any) -> float:
    if raw_value in (None, ""):
        return DEFAULT_DOWNLOAD_TIMEOUT_SECONDS
    try:
        value = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise AssetContractError(
            "download_timeout_seconds must be numeric",
            error_code="invalid_timeout",
        ) from exc
    if value <= 0 or value > 180:
        raise AssetContractError(
            "download_timeout_seconds must be between 0 and 180",
            error_code="invalid_timeout",
        )
    return value


def _coerce_max_bytes(raw_value: Any) -> int:
    if raw_value in (None, ""):
        return MAX_ASSET_BYTES
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise AssetContractError("max_bytes must be an integer", error_code="invalid_max_bytes") from exc
    if value < 1 or value > MAX_ASSET_DELIVERY_BYTES:
        raise AssetContractError(
            f"max_bytes must be between 1 and {MAX_ASSET_DELIVERY_BYTES}",
            error_code="invalid_max_bytes",
        )
    return value


def _append_unique_candidate(candidates: list[str], value: str | None) -> None:
    candidate = str(value or "").strip()
    if not candidate or candidate in candidates:
        return
    candidates.append(candidate)


async def _build_path_not_found_detail(
    *,
    source_kind: str,
    input_value: str,
) -> dict[str, Any]:
    normalized_candidates: list[str] = []
    normalized_input = str(input_value or "").strip()
    normalized_posix = normalized_input.replace("\\", "/").lstrip("./")

    _append_unique_candidate(normalized_candidates, normalized_input)

    if source_kind == SOURCE_KIND_WORKSPACE_PATH and normalized_posix:
        _append_unique_candidate(normalized_candidates, normalized_posix)
        _append_unique_candidate(normalized_candidates, f"{ASSET_URI_SCHEME}{normalized_posix.lstrip('/')}")

    hint = (
        "Use the asset.uri or canonical /files/... path returned by the previous tool step directly instead of rebuilding the path manually."
        if source_kind == SOURCE_KIND_WORKSPACE_PATH
        else "Verify the absolute local path exists in the current runtime, or move the file under an allowed workspace root and use a workspace-relative path."
    )

    return {
        "input": normalized_input,
        "normalized_candidates": normalized_candidates,
        "message": "Input path could not be found in the current runtime search roots.",
        "hint": hint,
    }


def _resolve_audio_mime_type(asset_info: dict[str, Any] | None) -> str:
    info = asset_info or {}
    generation_info = info.get("generation_info") if isinstance(info.get("generation_info"), dict) else {}
    for candidate in (
        generation_info.get("mime_type"),
        info.get("mime_type"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    return "audio/mpeg"


def _resolve_video_mime_type(asset_info: dict[str, Any] | None) -> str:
    info = asset_info or {}
    generation_info = info.get("generation_info") if isinstance(info.get("generation_info"), dict) else {}
    for candidate in (
        generation_info.get("mime_type"),
        info.get("mime_type"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    storage_key = str(info.get("storage_key") or "")
    suffix = Path(storage_key).suffix.lower()
    if suffix == ".mov":
        return "video/quicktime"
    if suffix == ".webm":
        return "video/webm"
    if suffix == ".mkv":
        return "video/x-matroska"
    return "video/mp4"


def _make_resolved_asset(
    *,
    source_kind: str,
    source_value: str,
    payload_bytes: bytes,
    mime_type: str | None,
    reference_kind: str,
    canonical_url: str | None,
    filename: str | None = None,
    resolved_source: str | None = None,
    source_key: str | None = None,
    local_path: str | None = None,
    workspace_path: str | None = None,
    asset_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> ResolvedAssetSource:
    # The Windows MIME registry may map a real .webp to image/png or have no
    # mapping. Use the container signature for locally read WebP originals.
    if (
        source_kind in {SOURCE_KIND_WORKSPACE_PATH, INTERNAL_SOURCE_KIND_LOCAL_PATH}
        and len(payload_bytes) >= 20
        and payload_bytes[:4] == b"RIFF"
        and payload_bytes[8:12] == b"WEBP"
        and payload_bytes[12:16] in {b"VP8 ", b"VP8L", b"VP8X"}
    ):
        mime_type = "image/webp"
    normalized_mime = normalize_mime_type(mime_type, fallback_source=filename or source_value)
    asset_kind = infer_asset_kind(mime_type=normalized_mime, source_hint=filename or source_value)
    resolved_filename = filename or guess_filename(
        source_value=source_value,
        mime_type=normalized_mime,
        asset_kind=asset_kind,
        source_kind=source_kind,
    )
    return ResolvedAssetSource(
        source_kind=source_kind,
        source_value=source_value,
        asset_kind=asset_kind,
        reference_kind=reference_kind,
        payload_bytes=payload_bytes,
        mime_type=normalized_mime,
        filename=resolved_filename,
        byte_size=len(payload_bytes),
        content_hash=canonical_sha256(payload_bytes),
        canonical_url=canonical_url,
        resolved_source=resolved_source,
        source_key=source_key,
        local_path=local_path,
        workspace_path=workspace_path,
        asset_id=asset_id,
        metadata=dict(metadata or {}),
    )


def _require_shareable_path(*paths: str | Path) -> None:
    if any(is_sensitive_upload_source(path) for path in paths):
        raise AssetContractError('Credential files are not shareable assets', error_code='sensitive_source', status_code=403)


async def _load_files_payload(
    *,
    file_key: str,
    context: dict[str, Any] | None,
    public_path: str | None = None,
    max_bytes: int | None = None,
) -> bytes:
    provider = None
    if isinstance(context, dict):
        provider = context.get("files_storage_provider")
    if callable(provider):
        storage = provider()
    else:
        storage = get_storage_router(context=context).get_storage("files")
    _require_shareable_path(file_key)
    if not await storage.exists(file_key):
        canonical_public_path = public_path or f"/files/{file_key}"
        raise AssetContractError(
            f"Files URL not found: {canonical_public_path}",
            error_code="asset_not_found",
            detail={
                "file_key": file_key,
                "input": canonical_public_path,
                "normalized_candidates": [canonical_public_path, f"{ASSET_URI_SCHEME}{file_key}"],
                "message": "Managed files path could not be found in the current runtime storage.",
                "hint": "Use the asset.uri or exact /files/... path returned by the previous tool step directly.",
            },
            status_code=404,
        )
    max_allowed_bytes = _coerce_max_bytes(max_bytes)
    stat = await storage.stat(file_key)
    byte_size = int(stat.get("size") or 0) if isinstance(stat, dict) else 0
    if byte_size > max_allowed_bytes:
        raise AssetContractError(
            f"Resolved asset exceeds max_bytes ({max_allowed_bytes})",
            error_code="asset_too_large",
            detail={"byte_size": byte_size, "max_bytes": max_allowed_bytes},
        )
    return await storage.read_bytes(file_key)


async def _read_owned_audio(
    storage: AudioStorageService, asset_id: str, canonical_url: str,
    context: dict[str, Any] | None, limit: int,
) -> tuple[dict[str, Any], bytes]:
    """Do not stat, open or buffer another owner's recording for off-device use."""
    from fastapi import HTTPException

    try:
        info = await storage.get_asset_info(asset_id)
        assert_asset_owner_access_allowed(
            canonical_url=canonical_url, asset_metadata=info, context=context, require_owner=True,
        )
        snapshot = dict(info)
        _ensure_stat_within_max_bytes(await storage.get_asset_stat(asset_id), max_allowed_bytes=limit)
        buffer = bytearray()
        async with storage.open_asset_stream(asset_id, expected_info=snapshot) as stream:
            while chunk := await stream.read(min(65536, limit + 1 - len(buffer))):
                if len(buffer) + len(chunk) > limit:
                    raise AssetContractError("Audio exceeds max_bytes", error_code="asset_too_large", status_code=413)
                buffer.extend(chunk)
        return snapshot, bytes(buffer)
    except (FileNotFoundError, HTTPException) as exc:
        raise AssetContractError("Audio unavailable", error_code="asset_not_found", status_code=404) from exc


async def resolve_source(
    *,
    source_kind: str,
    source_value: str,
    context: dict[str, Any] | None = None,
    max_bytes: int | None = None,
    download_timeout_seconds: float | None = None,
    require_owned_audio: bool = False,
) -> ResolvedAssetSource:
    if require_owned_audio:
        runtime = parse_runtime_asset_url(source_value) if source_kind == SOURCE_KIND_RUNTIME_ASSET_URL else None
        if not runtime or runtime[0] != ASSET_KIND_AUDIO:
            raise AssetContractError("Expected managed audio", error_code="invalid_source")
    max_allowed_bytes = _coerce_max_bytes(max_bytes)
    timeout_seconds = _coerce_timeout_seconds(download_timeout_seconds)
    normalized_value = str(source_value or "").strip()
    if not normalized_value:
        raise AssetContractError("source.value is required", error_code="invalid_source")

    if source_kind == SOURCE_KIND_PROFILE_UPLOAD_URL:
        profile = parse_profile_upload_url(normalized_value)
        if profile is None:
            raise AssetContractError("Expected a public profile image URL", error_code="invalid_source")
        family, filename, mime_type = profile
        canonical_url = f"{CANONICAL_ASSETS_PREFIX}{family}/{filename}"
        try:
            payload_bytes = await asyncio.to_thread(read_public_profile_image, family, filename, max_allowed_bytes)
        except FileNotFoundError as exc:
            raise AssetContractError("Public profile image not found", error_code="asset_not_found", status_code=404) from exc
        except PublicProfileImageTooLarge as exc:
            raise AssetContractError(
                f"Resolved asset exceeds max_bytes ({max_allowed_bytes})",
                error_code="asset_too_large", detail={"max_bytes": max_allowed_bytes},
            ) from exc
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=mime_type,
            reference_kind=SOURCE_KIND_PROFILE_UPLOAD_URL,
            canonical_url=canonical_url,
            filename=filename,
            resolved_source=canonical_url,
        )
    elif source_kind == SOURCE_KIND_ATTACHMENT_URL:
        public_path = normalize_public_url_path(normalized_value)
        if not public_path.startswith("/files/attachments/"):
            raise AssetContractError(
                "source.value must start with '/files/attachments/'",
                error_code="invalid_source",
            )
        file_key = normalize_relative_files_key(public_path[len("/files/") :], expected_prefix="attachments")
        payload_bytes = await _load_files_payload(
            file_key=file_key,
            context=context,
            public_path=public_path,
            max_bytes=max_allowed_bytes,
        )
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=None,
            reference_kind="attachment",
            canonical_url=public_path,
            filename=Path(file_key).name,
            resolved_source=public_path,
            source_key=file_key,
        )
    elif source_kind == SOURCE_KIND_FILES_URL:
        public_path = normalize_public_url_path(normalized_value)
        if not public_path.startswith("/files/"):
            raise AssetContractError(
                "source.value must start with '/files/'",
                error_code="invalid_source",
            )
        file_key = normalize_relative_files_key(public_path[len("/files/") :])
        payload_bytes = await _load_files_payload(
            file_key=file_key,
            context=context,
            public_path=public_path,
            max_bytes=max_allowed_bytes,
        )
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=None,
            reference_kind="files_url",
            canonical_url=public_path,
            filename=Path(file_key).name,
            resolved_source=public_path,
            source_key=file_key,
            workspace_path=file_key,
        )
    elif source_kind == SOURCE_KIND_RUNTIME_ASSET_URL:
        runtime_ref = parse_runtime_asset_url(normalized_value)
        if runtime_ref is None:
            raise AssetContractError(
                "source.value must be a canonical runtime asset URL",
                error_code="invalid_source",
            )
        asset_kind, asset_id, canonical_url = runtime_ref
        if asset_kind == ASSET_KIND_IMAGE:
            storage = ImageStorageService()
            stat = await storage.get_asset_stat(asset_id)
            _ensure_stat_within_max_bytes(stat, max_allowed_bytes=max_allowed_bytes)
            asset_info = await storage.load_metadata()
            asset_info = asset_info.get(asset_id) if isinstance(asset_info, dict) else None
            payload_bytes = await storage.read_asset_bytes(asset_id)
            import mimetypes

            from kait_os_main.core.common.image_media_type import detect_image_media_type_from_base64
            info = asset_info if isinstance(asset_info, dict) else {}
            generation_info = info.get("generation_info") if isinstance(info.get("generation_info"), dict) else {}
            # Sniff only a bounded header; do not flatten GIF or reinterpret SVG as PNG.
            detected_mime = detect_image_media_type_from_base64(base64.b64encode(payload_bytes[:3072]).decode("ascii"))
            stored_mime = mimetypes.guess_type(str(info.get("storage_key") or ""))[0]
            if stored_mime == "image/svg+xml" or detected_mime == "image/svg+xml" or "image/svg+xml" in {generation_info.get("mime_type"), info.get("mime_type")}:
                # SVG identity is security-sensitive: stale raster metadata must
                # never bypass static admission on public/signed delivery.
                mime_type = "image/svg+xml"
            else:
                mime_type = detected_mime or stored_mime or generation_info.get("mime_type") or info.get("mime_type") or "image/png"
        elif asset_kind == ASSET_KIND_AUDIO:
            storage = AudioStorageService()
            if require_owned_audio:
                asset_info, payload_bytes = await _read_owned_audio(
                    storage, asset_id, canonical_url, context, max_allowed_bytes,
                )
            else:
                stat = await storage.get_asset_stat(asset_id)
                _ensure_stat_within_max_bytes(stat, max_allowed_bytes=max_allowed_bytes)
                asset_info = await storage.get_asset_info(asset_id)
                payload_bytes = await storage.read_asset_bytes(asset_id)
            mime_type = _resolve_audio_mime_type(asset_info)
        else:
            storage = VideoStorageService()
            stat = await storage.get_asset_stat(asset_id)
            _ensure_stat_within_max_bytes(stat, max_allowed_bytes=max_allowed_bytes)
            asset_info = await storage.get_asset_info(asset_id)
            payload_bytes = await storage.read_asset_bytes(asset_id)
            mime_type = _resolve_video_mime_type(asset_info)
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=mime_type,
            reference_kind="runtime_asset",
            canonical_url=canonical_url,
            filename=f"{asset_id}{Path(canonical_url).suffix}",
            resolved_source=canonical_url,
            asset_id=asset_id,
            metadata=asset_info if isinstance(asset_info, dict) else {},
        )
    elif source_kind == SOURCE_KIND_WORKSPACE_PATH:
        file_service = FileService.from_context(context)
        resolved_path = await file_service.resolve_path(normalized_value, default_to_allowed=False)
        _require_shareable_path(normalized_value, resolved_path)
        if not await file_service.exists(resolved_path):
            raise AssetContractError(
                f"Workspace path not found: {normalized_value}",
                error_code="path_not_found",
                detail=await _build_path_not_found_detail(
                    source_kind=source_kind,
                    input_value=normalized_value,
                ),
                status_code=404,
            )
        if not await file_service.is_file(resolved_path):
            raise AssetContractError(
                f"Workspace path is not a file: {normalized_value}",
                error_code="invalid_source",
                detail={"input": normalized_value},
            )
        stat = await file_service.stat(resolved_path)
        byte_size = int(stat.get("size") or 0) if isinstance(stat, dict) else 0
        if byte_size > max_allowed_bytes:
            raise AssetContractError(
                f"Resolved asset exceeds max_bytes ({max_allowed_bytes})",
                error_code="asset_too_large",
                detail={"byte_size": byte_size, "max_bytes": max_allowed_bytes},
            )
        payload_bytes = await file_service.read_bytes(resolved_path)
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=None,
            reference_kind="workspace_file",
            canonical_url=None,
            filename=resolved_path.name,
            resolved_source=str(resolved_path),
            local_path=str(resolved_path),
        )
    elif source_kind == INTERNAL_SOURCE_KIND_LOCAL_PATH:
        file_service = FileService.from_context(context)
        requested_path = _canonicalize_local_path(normalized_value)
        resolved_path = await file_service.resolve_path(
            str(requested_path),
            default_to_allowed=False,
            operation="read",
        )
        _require_shareable_path(normalized_value, resolved_path)
        if not await file_service.exists(resolved_path):
            raise AssetContractError(
                f"Local path not found: {normalized_value}",
                error_code="path_not_found",
                detail=await _build_path_not_found_detail(
                    source_kind=source_kind,
                    input_value=normalized_value,
                ),
                status_code=404,
            )
        if not await file_service.is_file(resolved_path):
            raise AssetContractError(
                f"Local path is not a file: {normalized_value}",
                error_code="invalid_source",
                detail={"input": normalized_value},
            )
        stat = await file_service.stat(resolved_path)
        byte_size = int(stat.get("size") or 0) if isinstance(stat, dict) else 0
        if byte_size > max_allowed_bytes:
            raise AssetContractError(
                f"Resolved asset exceeds max_bytes ({max_allowed_bytes})",
                error_code="asset_too_large",
                detail={"byte_size": byte_size, "max_bytes": max_allowed_bytes},
            )
        payload_bytes = await file_service.read_bytes(resolved_path)
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=None,
            reference_kind="local_file",
            canonical_url=None,
            filename=resolved_path.name,
            resolved_source=str(resolved_path),
            local_path=str(resolved_path),
        )
    elif source_kind == SOURCE_KIND_DATA_URL:
        mime_type, payload_bytes = _parse_data_url(normalized_value, max_bytes=max_allowed_bytes)
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=mime_type,
            reference_kind="data_url",
            canonical_url=None,
            filename=None,
            resolved_source="[data-url]",
        )
    elif source_kind == SOURCE_KIND_HTTP_URL:
        parsed = urlparse(normalized_value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise AssetContractError(
                "source.value must be a valid http/https URL",
                error_code="invalid_source",
            )
        timeout = httpx.Timeout(timeout_seconds)
        request_headers_list = [_DEFAULT_WEB_HEADERS]
        if _is_wikimedia_host(normalized_value):
            request_headers_list.append(_WIKIMEDIA_RETRY_HEADERS)

        payload_bytes = b""
        content_type = None
        resolved_source_url = normalized_value
        for attempt_index, request_headers in enumerate(request_headers_list):
            try:
                transport = PublicNetworkAsyncHTTPTransport()
                async with httpx.AsyncClient(
                    timeout=timeout,
                    follow_redirects=False,
                    headers=request_headers,
                    trust_env=False,
                    transport=transport,
                ) as client:
                    current_url = normalized_value
                    for redirect_count in range(_MAX_REMOTE_REDIRECTS + 1):
                        safety_result = await validate_public_http_url(current_url)
                        if not safety_result.ok:
                            raise AssetContractError(
                                safety_result.error or "Remote URL is blocked by network safety policy",
                                error_code=safety_result.error_code or "blocked_private_url",
                                detail=safety_result.detail,
                            )
                        async with client.stream("GET", current_url) as response:
                            if response.status_code in _REDIRECT_STATUS_CODES:
                                location = response.headers.get("location")
                                if not location:
                                    raise AssetContractError(
                                        "Remote redirect is missing Location header",
                                        error_code="invalid_redirect",
                                    )
                                if redirect_count >= _MAX_REMOTE_REDIRECTS:
                                    raise AssetContractError(
                                        f"Remote URL exceeded redirect limit ({_MAX_REMOTE_REDIRECTS})",
                                        error_code="too_many_redirects",
                                    )
                                current_url = urljoin(str(response.url), location)
                                continue

                            response.raise_for_status()
                            content_type = response.headers.get("content-type")
                            chunks: list[bytes] = []
                            total = 0
                            async for chunk in response.aiter_bytes():
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if total > max_allowed_bytes:
                                    raise AssetContractError(
                                        f"Remote file exceeds max_bytes ({max_allowed_bytes})",
                                        error_code="asset_too_large",
                                    )
                                chunks.append(chunk)
                            payload_bytes = b"".join(chunks)
                            resolved_source_url = current_url
                            break
                if payload_bytes:
                    break
            except httpx.HTTPStatusError as exc:
                response = getattr(exc, "response", None)
                should_retry = (
                    response is not None
                    and response.status_code == 403
                    and attempt_index == 0
                    and len(request_headers_list) > 1
                )
                if should_retry:
                    continue
                raise
            except PublicNetworkAddressError as exc:
                safety_result = exc.result
                raise AssetContractError(
                    safety_result.error or "Remote URL is blocked by network safety policy",
                    error_code=safety_result.error_code or "blocked_private_url",
                    detail=safety_result.detail,
                ) from exc

        if not payload_bytes:
            raise AssetContractError("Downloaded asset is empty", error_code="invalid_source")
        resolved = _make_resolved_asset(
            source_kind=source_kind,
            source_value=normalized_value,
            payload_bytes=payload_bytes,
            mime_type=content_type,
            reference_kind="remote_url",
            canonical_url=None,
            filename=Path(parsed.path).name or None,
            resolved_source=resolved_source_url,
        )
    else:
        raise AssetContractError(
            f"Unsupported source.kind: {source_kind}",
            error_code="invalid_source_kind",
        )

    if resolved.byte_size > max_allowed_bytes:
        raise AssetContractError(
            f"Resolved asset exceeds max_bytes ({max_allowed_bytes})",
            error_code="asset_too_large",
            detail={"byte_size": resolved.byte_size, "max_bytes": max_allowed_bytes},
        )
    return resolved


async def resolve_canonical_url(
    canonical_url: str,
    *,
    context: dict[str, Any] | None = None,
    max_bytes: int | None = None,
) -> ResolvedAssetSource:
    public_path = normalize_public_url_path(canonical_url)
    if public_path.startswith("/files/attachments/"):
        return await resolve_source(
            source_kind=SOURCE_KIND_ATTACHMENT_URL,
            source_value=public_path,
            context=context,
            max_bytes=max_bytes,
        )
    if public_path.startswith("/files/"):
        return await resolve_source(
            source_kind=SOURCE_KIND_FILES_URL,
            source_value=public_path,
            context=context,
            max_bytes=max_bytes,
        )
    if parse_runtime_asset_url(public_path) is not None:
        return await resolve_source(
            source_kind=SOURCE_KIND_RUNTIME_ASSET_URL,
            source_value=public_path,
            context=context,
            max_bytes=max_bytes,
        )
    raise AssetContractError(
        "Unsupported canonical asset URL",
        error_code="invalid_canonical_url",
        detail={"canonical_url": canonical_url},
    )


async def read_canonical_asset_bytes(
    canonical_url: str,
    *,
    context: dict[str, Any] | None = None,
    max_bytes: int | None = None,
) -> tuple[bytes, str, str]:
    resolved = await resolve_canonical_url(canonical_url, context=context, max_bytes=max_bytes)
    return resolved.payload_bytes, resolved.mime_type, resolved.asset_kind


def _external_url_candidate_contexts(context: dict[str, Any] | None) -> list[dict[str, Any]]:
    candidate_contexts: list[dict[str, Any]] = []
    if isinstance(context, dict):
        candidate_contexts.append(context)

    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_context = get_tool_execution_context() or {}
    except Exception:
        tool_context = {}
    if isinstance(tool_context, dict) and tool_context is not context:
        candidate_contexts.append(tool_context)
    return candidate_contexts


def _resolve_external_url_from_contexts(
    candidate_contexts: list[dict[str, Any]],
    *,
    env_key: str,
) -> str | None:
    for candidate_context in candidate_contexts:
        for container_key in ("_user_env_cache", "env", "env_variables"):
            container = candidate_context.get(container_key)
            if not isinstance(container, dict):
                continue
            candidate = container.get(env_key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip().rstrip("/")
    return None


def _resolve_external_url_from_runtime(*, env_key: str) -> str | None:
    for candidate in (
        getattr(app_config, env_key, None),
        getattr(CoreConfig, env_key, None),
        os.getenv(env_key),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().rstrip("/")
    return None


def resolve_external_base_url(context: dict[str, Any] | None = None) -> str | None:
    candidate_contexts = _external_url_candidate_contexts(context)

    # Two-phase precedence is intentional: every dedicated Assets scope wins
    # over every legacy generic scope, including a stale explicit EXTERNAL_URL.
    for env_key in ("ASSETS_EXTERNAL_URL", "EXTERNAL_URL"):
        context_value = _resolve_external_url_from_contexts(candidate_contexts, env_key=env_key)
        if context_value:
            return context_value
        runtime_value = _resolve_external_url_from_runtime(env_key=env_key)
        if runtime_value:
            return runtime_value
    return None


__all__ = [
    "read_canonical_asset_bytes",
    "resolve_canonical_url",
    "resolve_external_base_url",
    "resolve_source",
]
