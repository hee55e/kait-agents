import asyncio
import base64
import hashlib
import ipaddress
import logging
import mimetypes
import re
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from kait_os_main.core.common.attachment_asset_uri import compact_attachment_asset_uri
from kait_os_main.core.common.public_profile_images import (
    PublicProfileImageTooLarge,
    parse_profile_upload_url,
    profile_upload_url_suffix,
    read_public_profile_image,
)
from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.interfaces.storage import StorageLocation
from kait_os_main.core.storage.router import StorageRouter

from ..core.support import MAX_FILE_SIZE_MB
from .image import ImageNormalizationError, optimize_image_for_model, prepare_base64_image_for_provider

logger = logging.getLogger(__name__)

_ASSET_URL_PATTERN = r"(/api/v1/(image|video|audio)-search/assets/([A-Za-z0-9_-]+))"
_MARKDOWN_ASSET_PATTERN = r"!\[(.*?)\]\((/api/v1/(image|video|audio)-search/assets/([A-Za-z0-9_-]+))\)"
_SYNTHETIC_GENERATED_ASSET_ID_PATTERN = re.compile(r"^generated-(?:image|video|audio)-\d+$", re.IGNORECASE)
_FILES_STORAGE_DOMAIN = "files"
_LOOPBACK_HOSTNAMES = {"localhost"}
_LOOPBACK_FETCH_ALLOWED_MIME_PREFIXES = ("image/", "audio/", "video/")
_LOOPBACK_FETCH_ALLOWED_MIME_TYPES = {"application/pdf"}
_MODEL_INPUT_IMAGE_DERIVATIVE_DIR = "_model_input"
_MODEL_INPUT_IMAGE_DERIVATIVE_EXT = ".jpg"
_MODEL_INPUT_IMAGE_DERIVATIVE_MIME = "image/jpeg"
_RUNTIME_ASSET_UNAVAILABLE_WARNING_INTERVAL_SECONDS = 300.0
_runtime_asset_unavailable_warning_state: dict[tuple[str, str], tuple[float, int]] = {}

FilesStorageProvider = Callable[[], Any]


def _match_runtime_asset_url(url: str | None) -> re.Match[str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    return re.search(_ASSET_URL_PATTERN, url.strip())


def _runtime_asset_unavailable_text(asset_type: str, source_url: str) -> str:
    label = {"image": "Image", "video": "Video", "audio": "Audio"}.get(asset_type, "Media")
    return f"[{label} asset unavailable: {source_url}]"


def _is_synthetic_generated_asset_id(asset_id: str | None) -> bool:
    return isinstance(asset_id, str) and bool(_SYNTHETIC_GENERATED_ASSET_ID_PATTERN.match(asset_id.strip()))


def _is_runtime_asset_not_found_error(exc: BaseException) -> bool:
    """Return true for expected stale/missing runtime asset lookups.

    Runtime asset references may be replayed from old history, worker output, or model
    markdown. A 404 means the reference is no longer storage truth; it should degrade
    into an unavailable placeholder rather than pollute engine ERROR logs.
    """
    status_code = getattr(exc, "status_code", None)
    if status_code == 404:
        return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 404:
        return True
    message = str(exc).lower()
    return "404" in message and ("not found" in message or "not_found" in message)


def _should_log_runtime_asset_unavailable_warning(
    *,
    asset_type: str,
    asset_id: str,
) -> tuple[bool, int]:
    key = (str(asset_type or "media"), str(asset_id or ""))
    now = time.monotonic()
    last_logged_at, suppressed_count = _runtime_asset_unavailable_warning_state.get(
        key,
        (0.0, 0),
    )
    if (
        last_logged_at <= 0
        or now - last_logged_at >= _RUNTIME_ASSET_UNAVAILABLE_WARNING_INTERVAL_SECONDS
    ):
        _runtime_asset_unavailable_warning_state[key] = (now, 0)
        return True, suppressed_count

    _runtime_asset_unavailable_warning_state[key] = (last_logged_at, suppressed_count + 1)
    return False, 0


@lru_cache(maxsize=1)
def _default_files_storage_router() -> StorageRouter:
    return StorageRouter(
        locations=[
            StorageLocation(
                domain=_FILES_STORAGE_DOMAIN,
                provider="local",
                root=str(CoreConfig.FILES_DIR),
            )
        ]
    )


def _resolve_default_files_storage() -> Any:
    return _default_files_storage_router().get_storage(_FILES_STORAGE_DOMAIN)


def _import_storage_service(asset_kind: str) -> Any:
    if asset_kind == "image":
        module_path = "kait_os_main.modules.image_manager.services.storage"
    elif asset_kind == "audio":
        module_path = "kait_os_main.modules.audio_manager.services.storage"
    else:
        module_path = "kait_os_main.modules.video_manager.services.storage"

    try:
        module = __import__(module_path, fromlist=["StorageService"])
        return module.StorageService
    except Exception as e:
        logger.warning("[MultimodalHandler] Failed to import %s storage service: %s", asset_kind, e)
        return None


def _resolve_video_mime(asset_info: dict[str, Any] | None) -> str:
    info = asset_info or {}
    storage_key = info.get("storage_key") or Path(str(info.get("local_path", ""))).name
    ext = Path(storage_key).suffix.lower().replace(".", "")
    if ext == "mov":
        return "video/quicktime"
    if ext == "mp4":
        return "video/mp4"
    return f"video/{ext}" if ext else "video/mp4"


def _resolve_audio_mime(asset_info: dict[str, Any] | None) -> str:
    info = asset_info or {}
    generation_info = info.get("generation_info") if isinstance(info.get("generation_info"), dict) else {}
    for candidate in (
        generation_info.get("mime_type"),
        info.get("mime_type"),
        mimetypes.guess_type(str(info.get("storage_key") or ""))[0],
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    return "audio/mpeg"


async def _get_asset_data(
    asset_type: str,
    asset_id: str,
    image_storage: Any,
    video_storage: Any,
    audio_storage: Any,
) -> tuple[bytes, str]:
    if asset_type == "image":
        if not image_storage:
            raise ValueError("Image storage service not available")
        data = await image_storage.read_asset_bytes(asset_id)
        return optimize_image_for_model(data)

    if asset_type == "audio":
        if not audio_storage:
            raise ValueError("Audio storage service not available")
        data = await audio_storage.read_asset_bytes(asset_id)
        info = await audio_storage.get_asset_info(asset_id)
        return data, _resolve_audio_mime(info)

    if asset_type == "video":
        if not video_storage:
            raise ValueError("Video storage service not available")
        data = await video_storage.read_asset_bytes(asset_id)
        size_mb = len(data) / (1024 * 1024)
        if size_mb > MAX_FILE_SIZE_MB:
            raise ValueError(f"Video {asset_id} is too large for inline injection ({size_mb:.1f}MB > {MAX_FILE_SIZE_MB:.1f}MB)")
        info = await video_storage.get_asset_info(asset_id)
        return data, _resolve_video_mime(info)

    raise ValueError(f"Unknown asset type: {asset_type}")


def _extract_files_storage_key(url: str) -> str | None:
    raw = str(url or "").strip()
    if not raw:
        return None

    try:
        parsed = urlparse(raw)
    except Exception:
        return None

    if parsed.scheme in {"http", "https"}:
        path = parsed.path or ""
    else:
        path = raw.split("?", 1)[0]

    if not path.startswith("/files/"):
        return None

    key = path[len("/files/") :].lstrip("/")
    if not key:
        return None

    normalized = key.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if ".." in parts:
        return None
    return "/".join(parts)


def _is_relative_files_url(url: str) -> bool:
    raw = str(url or "").strip()
    return raw.startswith("/files/")


def _is_loopback_http_url(url: str | None) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False
    if hostname in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _normalize_mime_type(value: str | None) -> str:
    return str(value or "").split(";", 1)[0].strip().lower()


async def _get_loopback_http_url_data(
    url: str,
    *,
    optimize_for_image: bool = False,
    mime_hint: str | None = None,
) -> tuple[bytes, str] | None:
    if not _is_loopback_http_url(url):
        return None

    try:
        path_mime = _normalize_mime_type(mimetypes.guess_type(urlparse(url).path)[0])
    except Exception:
        path_mime = ""
    hint_mime = _normalize_mime_type(mime_hint)
    requested_mime = path_mime or hint_mime
    if not (
        requested_mime.startswith(_LOOPBACK_FETCH_ALLOWED_MIME_PREFIXES)
        or requested_mime in _LOOPBACK_FETCH_ALLOWED_MIME_TYPES
    ):
        logger.warning(
            "[MultimodalHandler] Refusing non-media loopback URL before provider call: %s",
            url,
        )
        return None

    max_bytes = int(MAX_FILE_SIZE_MB * 1024 * 1024)
    try:
        import httpx

        timeout = httpx.Timeout(5.0, connect=2.0, read=5.0, write=5.0, pool=2.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    logger.warning(
                        "[MultimodalHandler] Loopback media URL returned status %s: %s",
                        response.status_code,
                        url,
                    )
                    return None
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        if int(content_length) > max_bytes:
                            logger.warning("[MultimodalHandler] Loopback media URL is too large: %s", url)
                            return None
                    except ValueError:
                        pass

                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        logger.warning("[MultimodalHandler] Loopback media URL exceeded size limit: %s", url)
                        return None
                    chunks.append(chunk)

                data = b"".join(chunks)
                response_mime = _normalize_mime_type(response.headers.get("content-type"))
    except Exception as e:
        logger.warning("[MultimodalHandler] Failed to fetch loopback media URL %s: %s", url, e)
        return None

    mime = response_mime or requested_mime or "application/octet-stream"

    if optimize_for_image:
        if not mime.startswith("image/"):
            logger.warning(
                "[MultimodalHandler] Loopback image URL returned non-image content: %s (%s)",
                url,
                mime,
            )
            return None
        try:
            optimized_data, optimized_mime = optimize_image_for_model(data)
        except Exception as exc:
            logger.warning(
                "[MultimodalHandler] Loopback image normalization failed for %s: %s",
                url,
                exc,
            )
            return None
        return optimized_data, optimized_mime
    return data, mime


def _iter_default_files_path_candidates(file_key: str):
    normalized = str(file_key or "").replace("\\", "/").strip("/")
    if not normalized:
        return
    parts = [part for part in normalized.split("/") if part]
    if not parts or ".." in parts:
        return

    seen: set[Path] = set()

    def _yield_candidate(path: Path):
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        yield path

    yield from _yield_candidate(Path(CoreConfig.FILES_DIR) / Path(*parts))
    if parts[0] == "attachments":
        attachment_tail = parts[1:]
        attachment_root = Path(CoreConfig.ATTACHMENTS_DIR)
        attachment_path = attachment_root if not attachment_tail else attachment_root / Path(*attachment_tail)
        yield from _yield_candidate(attachment_path)


def _read_default_files_path_bytes(file_key: str) -> bytes | None:
    for candidate in _iter_default_files_path_candidates(file_key):
        try:
            if candidate.is_file():
                return candidate.read_bytes()
        except Exception:
            continue
    return None


def _build_model_input_image_derivative_key(file_key: str, source_data: bytes) -> str | None:
    normalized = str(file_key or "").replace("\\", "/").strip("/")
    if not normalized:
        return None
    parts = [part for part in normalized.split("/") if part]
    if not parts or ".." in parts:
        return None
    source_path = Path(*parts)
    digest = hashlib.sha256(source_data).hexdigest()[:16]
    stem = source_path.stem or "image"
    derivative_name = f"{stem}-{digest}{_MODEL_INPUT_IMAGE_DERIVATIVE_EXT}"
    return "/".join((*source_path.parent.parts, _MODEL_INPUT_IMAGE_DERIVATIVE_DIR, derivative_name))


async def _ensure_files_model_input_image_derivative(
    *,
    file_key: str,
    source_data: bytes,
    files_storage: Any | None,
    guessed_mime: str | None,
) -> tuple[bytes, str, str | None]:
    derivative_data, derivative_mime = optimize_image_for_model(source_data)
    derivative_key = _build_model_input_image_derivative_key(file_key, source_data)
    if derivative_key and files_storage is not None:
        try:
            if not await files_storage.exists(derivative_key):
                await files_storage.write_bytes(derivative_key, derivative_data)
            return derivative_data, derivative_mime or _MODEL_INPUT_IMAGE_DERIVATIVE_MIME, f"/files/{derivative_key}"
        except Exception as exc:
            logger.warning(
                "[MultimodalHandler] Failed to persist model-input image derivative for %s: %s",
                file_key,
                exc,
            )

    return derivative_data, derivative_mime or _MODEL_INPUT_IMAGE_DERIVATIVE_MIME, None


async def _get_files_url_data(
    url: str,
    *,
    files_storage_provider: FilesStorageProvider | None = None,
    optimize_for_image: bool = False,
    mime_hint: str | None = None,
    return_derivative_url: bool = False,
) -> tuple[bytes, str] | tuple[bytes, str, str | None] | None:
    file_key = _extract_files_storage_key(url)
    if not file_key:
        return None

    try:
        provider = files_storage_provider or _resolve_default_files_storage
        files_storage = provider()
    except Exception as e:
        logger.warning("[MultimodalHandler] Failed to initialize files storage router: %s", e)
        data = _read_default_files_path_bytes(file_key) if files_storage_provider is None else None
        if data is None:
            return None
        guessed_mime = _normalize_mime_type(mimetypes.guess_type(file_key)[0]) or _normalize_mime_type(mime_hint)
        if optimize_for_image:
            optimized_data, optimized_mime, derivative_url = await _ensure_files_model_input_image_derivative(
                file_key=file_key,
                source_data=data,
                files_storage=None,
                guessed_mime=guessed_mime,
            )
            if return_derivative_url:
                return optimized_data, optimized_mime, derivative_url
            return optimized_data, optimized_mime
        if return_derivative_url:
            return data, guessed_mime or "application/octet-stream", None
        return data, guessed_mime or "application/octet-stream"

    try:
        if await files_storage.exists(file_key):
            data = await files_storage.read_bytes(file_key)
        elif files_storage_provider is None:
            data = _read_default_files_path_bytes(file_key)
            if data is None:
                return None
        else:
            return None
        guessed_mime = _normalize_mime_type(mimetypes.guess_type(file_key)[0]) or _normalize_mime_type(mime_hint)
        if optimize_for_image:
            optimized_data, optimized_mime, derivative_url = await _ensure_files_model_input_image_derivative(
                file_key=file_key,
                source_data=data,
                files_storage=files_storage,
                guessed_mime=guessed_mime,
            )
            if return_derivative_url:
                return optimized_data, optimized_mime, derivative_url
            return optimized_data, optimized_mime
        mime = guessed_mime or "application/octet-stream"
        if return_derivative_url:
            return data, mime, None
        return data, mime
    except Exception as e:
        logger.warning("[MultimodalHandler] Failed to read /files asset %s: %s", file_key, e)
        return None


async def _resolve_runtime_media_data(
    url: str,
    image_storage: Any,
    video_storage: Any,
    audio_storage: Any,
    *,
    files_storage_provider: FilesStorageProvider | None = None,
    optimize_for_image: bool = False,
    mime_hint: str | None = None,
    resolution_cache: dict[tuple[str, bool, str | None], tuple[bytes, str] | None] | None = None,
) -> tuple[bytes, str] | tuple[bytes, str, str | None] | None:
    cache_key = (str(url or ""), bool(optimize_for_image), str(mime_hint) if mime_hint else None)
    if resolution_cache is not None and cache_key in resolution_cache:
        return resolution_cache[cache_key]

    resolved: tuple[bytes, str] | tuple[bytes, str, str | None] | None
    match = re.search(_ASSET_URL_PATTERN, url)
    if match:
        asset_type, asset_id = match.group(2), match.group(3)
        if _is_synthetic_generated_asset_id(asset_id):
            logger.warning(
                "[MultimodalHandler] Synthetic generated %s asset id is not storage truth: %s",
                asset_type,
                asset_id,
            )
            resolved = None
        else:
            try:
                resolved = await _get_asset_data(asset_type, asset_id, image_storage, video_storage, audio_storage)
            except Exception as e:
                if _is_runtime_asset_not_found_error(e):
                    should_warn, suppressed_count = _should_log_runtime_asset_unavailable_warning(
                        asset_type=asset_type,
                        asset_id=asset_id,
                    )
                    if should_warn:
                        suppressed_suffix = (
                            f" Suppressed duplicate warnings since last emission: {suppressed_count}."
                            if suppressed_count
                            else ""
                        )
                        logger.warning(
                            "[MultimodalHandler] Runtime %s asset unavailable: %s (%s)%s",
                            asset_type,
                            asset_id,
                            e,
                            suppressed_suffix,
                        )
                else:
                    logger.error("[MultimodalHandler] Failed to resolve %s asset %s: %s", asset_type, asset_id, e)
                resolved = None
    else:
        resolved = await _get_files_url_data(
            url,
            files_storage_provider=files_storage_provider,
            optimize_for_image=optimize_for_image,
            mime_hint=mime_hint,
            return_derivative_url=optimize_for_image,
        )
        if resolved is None:
            resolved = await _get_loopback_http_url_data(
                url,
                optimize_for_image=optimize_for_image,
                mime_hint=mime_hint,
            )

    if resolution_cache is not None:
        resolution_cache[cache_key] = resolved
    return resolved


class _ResolvedAssetPart(dict[str, Any]):
    """Lookup receipt on the detached part, not a serializable metadata key."""

    _source: str
    _payload: str


def _resolved_part(part: dict[str, Any], source: str, payload: str) -> _ResolvedAssetPart:
    resolved = _ResolvedAssetPart(part)
    resolved._source, resolved._payload = source, payload
    return resolved


def resolved_asset_source(part: object, payload: str) -> str | None:
    """Only a successful resolver lookup binds a source to these exact bytes."""
    if isinstance(part, _ResolvedAssetPart) and getattr(part, "_payload", None) is payload:
        return part._source
    return None


async def _resolve_structured_asset_part(
    part: dict[str, Any],
    image_storage: Any,
    video_storage: Any,
    audio_storage: Any,
    *,
    files_storage_provider: FilesStorageProvider | None = None,
    resolution_cache: dict[tuple[str, bool, str | None], tuple[bytes, str] | None] | None = None,
    preserve_user_image: bool = False,
) -> list[dict[str, Any]] | None:
    if part.get("type") != "image_url":
        return None

    url = part.get("image_url", {}).get("url", "")
    if not isinstance(url, str) or not url:
        return [part]
    if url.strip()[:5].lower() == "data:":
        try:
            normalized_payload, normalized_mime = await asyncio.to_thread(
                prepare_base64_image_for_provider, url,
                preserve_supported_dimensions=preserve_user_image,
            )
        except ImageNormalizationError as exc:
            logger.warning("[MultimodalHandler] Invalid inline image excluded before provider call: %s", exc)
            return [{"type": "text", "text": "[Inline image unavailable: invalid image data]"}]
        part["image_url"]["url"] = f"data:{normalized_mime};base64,{normalized_payload}"
        part["image_url"]["mime_type"] = normalized_mime
        return [part]

    # Only managed user attachment references use this original-byte path.
    # Tool/gallery assets and ordinary URL resolution keep their existing policy.
    managed_attachment = preserve_user_image and url.startswith("/files/attachments/")
    if profile_upload_url_suffix(url.strip()) is not None:
        profile = parse_profile_upload_url(url.strip())
        if profile is None:
            return [{"type": "text", "text": "[Public profile image unavailable]"}]
        family, filename, mime = profile
        if mime == "image/svg+xml":
            return [{"type": "text", "text": "[Public profile SVG is not available as model image input; use a PNG or JPEG.]"}]
        cache_key = (url, True, "public_profile_image")
        resolved = resolution_cache.get(cache_key) if resolution_cache is not None else None
        if resolution_cache is None or cache_key not in resolution_cache:
            try:
                data = await asyncio.to_thread(
                    read_public_profile_image, family, filename, int(MAX_FILE_SIZE_MB * 1024 * 1024),
                )
                resolved = (data, mime)
            except (OSError, PublicProfileImageTooLarge):
                resolved = None
            if resolution_cache is not None:
                resolution_cache[cache_key] = resolved
        if not resolved:
            return [{"type": "text", "text": "[Public profile image unavailable]"}]
    else:
        resolved = await _resolve_runtime_media_data(
            url,
            image_storage,
            video_storage,
            audio_storage,
            files_storage_provider=files_storage_provider,
            optimize_for_image=not managed_attachment,
            mime_hint="image/png",
            resolution_cache=resolution_cache,
        )
    if not resolved:
        runtime_asset_match = _match_runtime_asset_url(url)
        if runtime_asset_match:
            asset_type = runtime_asset_match.group(2)
            logger.warning("[MultimodalHandler] Unresolvable runtime %s URL: %s", asset_type, url)
            return [{"type": "text", "text": _runtime_asset_unavailable_text(asset_type, url)}]
        if _is_relative_files_url(url) or _is_loopback_http_url(url):
            logger.warning("[MultimodalHandler] Unresolvable local image URL: %s", url)
            return [{"type": "text", "text": f"[Local image unavailable: {url}]"}]
        return [part]

    data, mime, derivative_url = (*resolved, None)[:3]
    b64 = base64.b64encode(data).decode("ascii")
    if managed_attachment:
        try:
            b64, mime = await asyncio.to_thread(
                prepare_base64_image_for_provider, b64, preserve_supported_dimensions=True,
            )
        except ImageNormalizationError as exc:
            logger.warning("[MultimodalHandler] Invalid managed attachment image: %s", exc)
            return [{"type": "text", "text": f"[Local image unavailable: {url}]"}]
    elif not mime.startswith("image/"):
        return [part]
    part["image_url"]["url"] = f"data:{mime};base64,{b64}"
    part["image_url"]["detail"] = part.get("image_url", {}).get("detail") or "auto"
    part["image_url"]["mime_type"] = mime
    part["image_url"]["source_url"] = url
    if derivative_url:
        part["image_url"]["model_input_url"] = derivative_url
    logger.info("[MultimodalHandler] Resolved structured image %s for model input", url)
    resolved_part = _resolved_part(part, url, part["image_url"]["url"])
    return [resolved_part, {"type": "text", "text": f"\n[Image Source: {url}]"}]


async def _resolve_structured_file_part(
    part: dict[str, Any],
    image_storage: Any,
    video_storage: Any,
    audio_storage: Any,
    *,
    files_storage_provider: FilesStorageProvider | None = None,
    resolution_cache: dict[tuple[str, bool, str | None], tuple[bytes, str] | None] | None = None,
) -> list[dict[str, Any]] | None:
    if part.get("type") != "file":
        return None
    if "video_window" in part:
        # Do not base64-expand entire videos from every historical window.
        # The provider selects recent windows first, then rechecks scope and digest.
        return [part]

    url = (
        part.get("file_url")
        or part.get("reference")
        or part.get("url")
    )
    if not isinstance(url, str) or not url:
        return [part]

    resolved = await _resolve_runtime_media_data(
        url,
        image_storage,
        video_storage,
        audio_storage,
        files_storage_provider=files_storage_provider,
        optimize_for_image=False,
        mime_hint=part.get("mime_type"),
        resolution_cache=resolution_cache,
    )
    if not resolved:
        runtime_asset_match = _match_runtime_asset_url(url)
        if runtime_asset_match:
            asset_type = runtime_asset_match.group(2)
            logger.warning("[MultimodalHandler] Unresolvable runtime %s file URL: %s", asset_type, url)
            return [{"type": "text", "text": _runtime_asset_unavailable_text(asset_type, url)}]
        if _is_relative_files_url(url) or _is_loopback_http_url(url):
            logger.warning("[MultimodalHandler] Unresolvable local file URL: %s", url)
            return [{"type": "text", "text": f"[Local file unavailable: {url}]"}]
        return [part]

    data, mime = resolved
    part["file_data"] = base64.b64encode(data).decode("utf-8")
    if not isinstance(part.get("mime_type"), str) or not part.get("mime_type"):
        part["mime_type"] = mime
    logger.info("[MultimodalHandler] Resolved structured file %s", url)
    model_source = compact_attachment_asset_uri(url) or url
    resolved_part = _resolved_part(part, url, part["file_data"])
    return [resolved_part, {"type": "text", "text": f"\n[File Source: {model_source}]"}]


async def _resolve_markdown_asset_text(
    text: str,
    image_storage: Any,
    video_storage: Any,
    audio_storage: Any,
    *,
    resolution_cache: dict[tuple[str, bool, str | None], tuple[bytes, str] | None] | None = None,
) -> list[dict[str, Any]]:
    matches = list(re.finditer(_MARKDOWN_ASSET_PATTERN, text))
    if not matches:
        return [{"type": "text", "text": text}]

    new_parts: list[dict[str, Any]] = []
    last_index = 0
    for match in matches:
        start, end = match.span()
        if start > last_index:
            new_parts.append({"type": "text", "text": text[last_index:start]})

        asset_type, asset_id, source_url = match.group(3), match.group(4), match.group(2)
        if _is_synthetic_generated_asset_id(asset_id):
            logger.warning(
                "[MultimodalHandler] Synthetic generated markdown %s asset id is not storage truth: %s",
                asset_type,
                asset_id,
            )
            new_parts.append({"type": "text", "text": _runtime_asset_unavailable_text(asset_type, source_url)})
            last_index = end
            continue
        try:
            resolved = await _resolve_runtime_media_data(
                source_url,
                image_storage,
                video_storage,
                audio_storage,
                optimize_for_image=asset_type == "image",
                mime_hint="image/png" if asset_type == "image" else None,
                resolution_cache=resolution_cache,
            )
            if not resolved:
                new_parts.append({"type": "text", "text": _runtime_asset_unavailable_text(asset_type, source_url)})
                last_index = end
                continue
            data, mime = resolved
            b64 = base64.b64encode(data).decode("utf-8")
            if asset_type == "image":
                new_parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "auto"}})
            else:
                new_parts.append({"type": "inline_data", "mime_type": mime, "data": b64})
            new_parts.append({"type": "text", "text": f"\n[Image Source: {source_url}]"})
            logger.info("[MultimodalHandler] Resolved markdown %s asset %s", asset_type, asset_id)
        except Exception as e:
            if _is_runtime_asset_not_found_error(e):
                logger.warning(
                    "[MultimodalHandler] Markdown %s asset unavailable: %s (%s)",
                    asset_type,
                    asset_id,
                    e,
                )
            else:
                logger.error("[MultimodalHandler] Failed to resolve markdown %s asset %s: %s", asset_type, asset_id, e)
            new_parts.append({"type": "text", "text": _runtime_asset_unavailable_text(asset_type, source_url)})
        last_index = end

    if last_index < len(text):
        new_parts.append({"type": "text", "text": text[last_index:]})
    return new_parts


def _initialize_storages() -> tuple[Any, Any, Any]:
    image_storage_cls = _import_storage_service("image")
    video_storage_cls = _import_storage_service("video")
    audio_storage_cls = _import_storage_service("audio")
    if not image_storage_cls and not video_storage_cls and not audio_storage_cls:
        logger.error("[MultimodalHandler] No storage services available (Image/Video/Audio). Local asset resolution disabled.")
        return None, None, None
    try:
        image_storage = image_storage_cls() if image_storage_cls else None
        video_storage = video_storage_cls() if video_storage_cls else None
        audio_storage = audio_storage_cls() if audio_storage_cls else None
        return image_storage, video_storage, audio_storage
    except Exception as e:
        logger.warning("Failed to initialize StorageServices: %s", e)
        return None, None, None


def _unpack_initialized_storages(raw_storages: Any) -> tuple[Any, Any, Any]:
    if isinstance(raw_storages, tuple):
        if len(raw_storages) == 3:
            return raw_storages
        if len(raw_storages) == 2:
            return raw_storages[0], raw_storages[1], None
    return None, None, None


async def resolve_local_assets(
    messages: list[Any],
    *,
    files_storage_provider: FilesStorageProvider | None = None,
) -> None:
    """
    로컬 에셋 URL을 LLM 직전 data URL/base64로 치환합니다. (in-place)
    """
    image_storage, video_storage, audio_storage = _unpack_initialized_storages(_initialize_storages())
    if not image_storage and not video_storage and not audio_storage:
        logger.debug(
            "[MultimodalHandler] Image/Video/Audio storage unavailable. "
            "Only /files resolution path will run."
        )

    resolution_cache: dict[tuple[str, bool, str | None], tuple[bytes, str] | None] = {}

    for message in messages:
        if not hasattr(message, "content") or not isinstance(message.content, list):
            continue

        new_content: list[dict[str, Any] | Any] = []
        for part in message.content:
            if not isinstance(part, dict):
                new_content.append(part)
                continue

            structured_resolved = await _resolve_structured_asset_part(
                part,
                image_storage,
                video_storage,
                audio_storage,
                files_storage_provider=files_storage_provider,
                resolution_cache=resolution_cache,
                preserve_user_image=getattr(message, "role", None) == "user",
            )
            if structured_resolved is not None:
                new_content.extend(structured_resolved)
                continue

            file_resolved = await _resolve_structured_file_part(
                part,
                image_storage,
                video_storage,
                audio_storage,
                files_storage_provider=files_storage_provider,
                resolution_cache=resolution_cache,
            )
            if file_resolved is not None:
                new_content.extend(file_resolved)
                continue

            if part.get("type") == "text":
                text = part.get("text", "")
                if isinstance(text, str):
                    resolved_text_parts = await _resolve_markdown_asset_text(
                        text,
                        image_storage,
                        video_storage,
                        audio_storage,
                        resolution_cache=resolution_cache,
                    )
                    if resolved_text_parts == [{"type": "text", "text": text}]:
                        new_content.append(part)
                    else:
                        new_content.extend(resolved_text_parts)
                    continue

            new_content.append(part)
        message.content = new_content
