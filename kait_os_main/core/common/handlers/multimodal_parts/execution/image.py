import base64
import logging
import math
import warnings
from io import BytesIO
from typing import Any

try:
    from PIL import Image
except ImportError:  # pragma: no cover - required in production, guarded for diagnostics
    Image = None  # type: ignore[assignment]

from kait_os_main.core.common.utils import get_attachment_content, get_attachment_mime_type

from ..core.support import MAX_FILE_SIZE_MB

logger = logging.getLogger(__name__)

_IMAGE_MIME_PREFIX = "image/"
_PROVIDER_RASTER_MIME_BY_FORMAT = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
    "ICO": "image/x-icon",
}
_DEFAULT_PROVIDER_IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})

# Provider hard limits for image input. A request whose image needs more than
# this many 32x32 patches is rejected outright -- the API does not downscale it
# to fit, so a single 600dpi A4 scan (4960x7016 = 34,100 patches) or a phone
# panorama (12000x3000 = 35,250) would kill the whole turn with a 400. Keeping
# our own bound lets us shrink locally and keep the turn alive.
_MAX_PROVIDER_IMAGE_PATCHES = 30_000
_MAX_PROVIDER_IMAGE_SIDE = 65_535
_PATCH_EDGE = 32


class ImageNormalizationError(ValueError):
    """Raised when bytes cannot be made into a safe provider-visible raster image."""


def _to_attachment_dict(attachment: Any) -> dict[str, Any]:
    if isinstance(attachment, dict):
        return attachment
    if hasattr(attachment, "model_dump"):
        try:
            return attachment.model_dump()
        except Exception:
            return {}
    try:
        return dict(attachment)
    except Exception:
        return {}


def _decode_data_url_payload(content_base64: str) -> tuple[str, str]:
    detected_mime = ""
    payload = str(content_base64 or "").strip()
    if payload[:5].lower() == "data:":
        header, separator, body = payload.partition(",")
        metadata = header.split(":", 1)[1] if ":" in header else ""
        metadata_parts = [part.strip() for part in metadata.split(";")]
        if not separator or not any(part.lower() == "base64" for part in metadata_parts[1:]):
            raise ImageNormalizationError("Image data URL must contain a base64 payload")
        payload = body
        detected_mime = metadata_parts[0].lower() if metadata_parts else ""
    return payload, detected_mime


def _decode_base64_image_bytes(content_base64: str) -> tuple[bytes, str]:
    if not isinstance(content_base64, str) or not content_base64.strip():
        raise ImageNormalizationError("Image base64 payload is empty")

    payload, detected_mime = _decode_data_url_payload(content_base64)
    compact_payload = "".join(payload.split())
    if not compact_payload:
        raise ImageNormalizationError("Image base64 payload is empty")

    padded_payload = compact_payload + ("=" * ((4 - len(compact_payload) % 4) % 4))
    try:
        image_data = base64.b64decode(padded_payload, altchars=b"-_", validate=True)
    except Exception as exc:
        raise ImageNormalizationError("Image payload is not valid base64") from exc
    if not image_data:
        raise ImageNormalizationError("Decoded image payload is empty")
    return image_data, detected_mime


def optimize_image_for_model(
    image_data: bytes,
    model_name: str | None = None,
    max_size_mb: float | None = None,
    max_long_edge: int = 2048,
) -> tuple[bytes, str]:
    """Create a bounded RGB/JPEG derivative from a decoded raster image.

    Pillow is the format authority for this path. Text/XML formats such as SVG belong to
    the document/code attachment pipeline and are not sniffed or rendered here.
    """
    del model_name  # compatibility-only parameter
    if not isinstance(image_data, (bytes, bytearray, memoryview)) or not image_data:
        raise ImageNormalizationError("Image data is empty")
    if Image is None:
        raise ImageNormalizationError("Pillow image decoder is unavailable")

    source_data = bytes(image_data)

    limit_mb = MAX_FILE_SIZE_MB if max_size_mb is None else max_size_mb
    limit_bytes = max(1, int(limit_mb * 1024 * 1024))

    try:
        decompression_warning = getattr(Image, "DecompressionBombWarning", Warning)
        with warnings.catch_warnings():
            warnings.simplefilter("error", decompression_warning)
            with Image.open(BytesIO(source_data)) as opened_image:
                opened_image.seek(0)
                try:
                    from PIL import ImageOps

                    image = ImageOps.exif_transpose(opened_image)
                except Exception as exc:
                    logger.debug("EXIF transpose not applied: %s", exc)
                    image = opened_image.copy()
                image.load()

                if image.width <= 0 or image.height <= 0:
                    raise ImageNormalizationError("Decoded image dimensions are invalid")

                has_alpha = "A" in image.getbands() or "transparency" in image.info
                if has_alpha:
                    rgba_image = image.convert("RGBA")
                    background = Image.new("RGB", rgba_image.size, (255, 255, 255))
                    background.paste(rgba_image, mask=rgba_image.getchannel("A"))
                    image = background
                elif image.mode != "RGB":
                    image = image.convert("RGB")

                if max_long_edge > 0 and max(image.size) > max_long_edge:
                    resampling = getattr(Image, "Resampling", Image).LANCZOS
                    image.thumbnail((max_long_edge, max_long_edge), resampling)

                jpeg_data = b""
                selected_quality = 85
                for quality in (85, 75, 65, 55, 45, 35, 25):
                    buffer = BytesIO()
                    image.save(buffer, format="JPEG", quality=quality, optimize=True)
                    jpeg_data = buffer.getvalue()
                    selected_quality = quality
                    if len(jpeg_data) <= limit_bytes:
                        break

                while len(jpeg_data) > limit_bytes and max(image.size) > 256:
                    next_long_edge = max(256, int(max(image.size) * 0.8))
                    resampling = getattr(Image, "Resampling", Image).LANCZOS
                    image.thumbnail((next_long_edge, next_long_edge), resampling)
                    buffer = BytesIO()
                    image.save(buffer, format="JPEG", quality=selected_quality, optimize=True)
                    jpeg_data = buffer.getvalue()

                if not jpeg_data:
                    raise ImageNormalizationError("JPEG encoder returned an empty image")
                if len(jpeg_data) > limit_bytes:
                    raise ImageNormalizationError(
                        f"Image could not be reduced below the {limit_mb:.2f}MB provider limit"
                    )

                logger.info(
                    "Optimized model-input image: %.1fKB size=%sx%s quality=%d",
                    len(jpeg_data) / 1024,
                    image.size[0],
                    image.size[1],
                    selected_quality,
                )
                return jpeg_data, "image/jpeg"
    except ImageNormalizationError:
        raise
    except Exception as exc:
        raise ImageNormalizationError("Image data could not be decoded as a supported raster image") from exc


def normalize_base64_image_for_model(
    content_base64: str,
    *,
    model_name: str | None = None,
    max_size_mb: float | None = None,
    max_long_edge: int = 2048,
) -> tuple[str, str]:
    """Validate/base64-decode an image and return a normalized provider payload."""
    image_bytes, _declared_mime = _decode_base64_image_bytes(content_base64)
    optimized_bytes, optimized_mime = optimize_image_for_model(
        image_bytes,
        model_name=model_name,
        max_size_mb=max_size_mb,
        max_long_edge=max_long_edge,
    )
    return base64.b64encode(optimized_bytes).decode("ascii"), optimized_mime


def normalize_image_data_url_for_model(
    data_url: str,
    *,
    model_name: str | None = None,
    max_size_mb: float | None = None,
    max_long_edge: int = 2048,
) -> str:
    if not isinstance(data_url, str) or data_url.strip()[:5].lower() != "data:":
        raise ImageNormalizationError("Expected an inline image data URL")
    payload, mime = normalize_base64_image_for_model(
        data_url,
        model_name=model_name,
        max_size_mb=max_size_mb,
        max_long_edge=max_long_edge,
    )
    return f"data:{mime};base64,{payload}"


def count_image_patches(width: int, height: int) -> int:
    """Count the 32x32 patches an image covers on the provider token grid."""
    if width <= 0 or height <= 0:
        return 0
    return math.ceil(width / _PATCH_EDGE) * math.ceil(height / _PATCH_EDGE)


def _long_edge_for_patch_budget(width: int, height: int, max_patches: int) -> int:
    """Longest edge whose aspect-preserving size stays inside the patch budget.

    Binary search rather than the closed-form shrink factor because the rounded
    patch grid (ceil per axis) can land one patch over a computed estimate.
    """
    long_edge = max(width, height)
    if max_patches <= 0 or count_image_patches(width, height) <= max_patches:
        return long_edge

    def fits(candidate_long_edge: int) -> bool:
        # Predict the dependent axis with ceil, not round: Pillow's thumbnail()
        # rounds that axis up (measured 3000*11010/12000 = 2752.5 -> 2753), so a
        # round() prediction can accept a size that lands one patch row over.
        if width >= height:
            candidate = (candidate_long_edge, max(1, math.ceil(height * candidate_long_edge / width)))
        else:
            candidate = (max(1, math.ceil(width * candidate_long_edge / height)), candidate_long_edge)
        return count_image_patches(*candidate) <= max_patches

    low, high, best = 1, long_edge, 1
    while low <= high:
        mid = (low + high) // 2
        if fits(mid):
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    return best


def prepare_base64_image_for_provider(
    content_base64: str,
    *,
    supported_mime_types: set[str] | frozenset[str] | None = None,
    max_size_mb: float | None = None,
    max_long_edge: int = 2048,
    preserve_supported_dimensions: bool = False,
    max_patches: int | None = None,
) -> tuple[str, str]:
    """Validate provider-bound raster bytes while avoiding needless JPEG re-encoding.

    Valid, provider-supported raster images are preserved byte-for-byte after strict
    base64 decoding plus Pillow ``verify()``/``load()`` checks. Unsupported raster
    formats and images above provider bounds are normalized through
    :func:`optimize_image_for_model`. Non-raster payloads fail closed.
    """
    image_bytes, _declared_mime = _decode_base64_image_bytes(content_base64)
    normalized_supported = {
        "image/jpeg" if str(mime).strip().lower() == "image/jpg" else str(mime).strip().lower()
        for mime in (supported_mime_types or _DEFAULT_PROVIDER_IMAGE_MIME_TYPES)
        if str(mime).strip()
    }

    if Image is None:
        raise ImageNormalizationError("Pillow image decoder is unavailable")

    try:
        decompression_warning = getattr(Image, "DecompressionBombWarning", Warning)
        with warnings.catch_warnings():
            warnings.simplefilter("error", decompression_warning)
            with Image.open(BytesIO(image_bytes)) as probe:
                source_format = str(probe.format or "").upper()
                probe.verify()
            with Image.open(BytesIO(image_bytes)) as decoded:
                decoded.load()
                width, height = decoded.size
    except Exception as exc:
        raise ImageNormalizationError("Image data could not be decoded as a supported raster image") from exc

    if width <= 0 or height <= 0:
        raise ImageNormalizationError("Decoded image dimensions are invalid")

    detected_mime = _PROVIDER_RASTER_MIME_BY_FORMAT.get(source_format)
    limit_mb = MAX_FILE_SIZE_MB if max_size_mb is None else max_size_mb
    limit_bytes = max(1, int(limit_mb * 1024 * 1024))
    # Common user image input defers supported image dimensions to Direct.
    # Unsupported or byte-oversized encodings still use the bounded fallback.
    exceeds_dimensions = (
        not preserve_supported_dimensions and max_long_edge > 0 and max(width, height) > max_long_edge
    )
    # Provider-side hard limits apply even when we otherwise preserve the
    # caller's pixels: an over-budget image is refused, not downscaled, so the
    # bound has to be enforced here or the request dies.
    patch_budget = _MAX_PROVIDER_IMAGE_PATCHES if max_patches is None else max_patches
    side_overflow = max(width, height) > _MAX_PROVIDER_IMAGE_SIDE
    patch_overflow = patch_budget > 0 and count_image_patches(width, height) > patch_budget
    requires_normalization = (
        not detected_mime
        or detected_mime not in normalized_supported
        or len(image_bytes) > limit_bytes
        or exceeds_dimensions
        or side_overflow
        or patch_overflow
    )
    if requires_normalization:
        effective_long_edge = max_long_edge
        if patch_overflow or side_overflow:
            budget_edge = (
                _long_edge_for_patch_budget(width, height, patch_budget)
                if patch_overflow
                else max(width, height)
            )
            budget_edge = min(budget_edge, _MAX_PROVIDER_IMAGE_SIDE)
            effective_long_edge = (
                budget_edge
                if effective_long_edge <= 0
                else min(effective_long_edge, budget_edge)
            )
            logger.info(
                "Image input trimmed for provider patch budget: %sx%s (%d patches) -> long edge %d (budget %d)",
                width,
                height,
                count_image_patches(width, height),
                effective_long_edge,
                patch_budget,
            )
        optimized_bytes, optimized_mime = optimize_image_for_model(
            image_bytes,
            max_size_mb=max_size_mb,
            max_long_edge=effective_long_edge,
        )
        if normalized_supported and optimized_mime not in normalized_supported:
            raise ImageNormalizationError(f"Provider does not support normalized image type: {optimized_mime}")
        return base64.b64encode(optimized_bytes).decode("ascii"), optimized_mime

    return base64.b64encode(image_bytes).decode("ascii"), detected_mime


def _normalize_image_attachment(
    attachment: dict[str, Any],
    *,
    index: int,
    model_name: str | None,
) -> str | None:
    content_base64 = get_attachment_content(attachment)
    mime = str(get_attachment_mime_type(attachment, default="image/jpeg") or "").lower()

    if not mime.startswith(_IMAGE_MIME_PREFIX) or not content_base64:
        return None

    try:
        optimized_payload, optimized_mime = normalize_base64_image_for_model(
            content_base64,
            model_name=model_name,
        )
    except ImageNormalizationError as exc:
        logger.warning("Attachment %d excluded because image normalization failed: %s", index, exc)
        return None
    return f"data:{optimized_mime};base64,{optimized_payload}"


def extract_image_data_urls(attachments: list | None, model_name: str | None = None) -> list[str]:
    """Extract only attachments that can be normalized into safe image data URLs."""
    if not attachments:
        logger.debug("No attachments provided")
        return []

    logger.info("[MultimodalHandler] Extracting images from %d attachments", len(attachments))
    image_urls: list[str] = []

    for index, attachment in enumerate(attachments):
        data = _to_attachment_dict(attachment)
        if not data:
            continue
        result = _normalize_image_attachment(data, index=index, model_name=model_name)
        if result:
            image_urls.append(result)
        else:
            logger.debug("Attachment %d skipped for image extraction", index)

    logger.info("Extracted %d images from attachments", len(image_urls))
    return image_urls


def extract_media_parts(attachments: list | None) -> list[dict[str, Any]]:
    """첨부파일에서 오디오/비디오 파트를 추출합니다."""
    if not attachments:
        return []

    media_parts: list[dict[str, Any]] = []
    for attachment in attachments:
        try:
            data = _to_attachment_dict(attachment)
            mime = get_attachment_mime_type(data, default="")
            if not (mime.startswith("audio/") or mime.startswith("video/")):
                continue

            content_base64 = get_attachment_content(data)
            if not content_base64:
                continue
            if content_base64.startswith("data:"):
                content_base64 = content_base64.split(",", 1)[1]

            media_parts.append({"type": "inline_data", "mime_type": mime, "data": content_base64})
            logger.info("Extracted media part: %s (%s)", data.get("filename"), mime)
        except Exception as exc:
            logger.error("Error processing media attachment: %s", exc)
    return media_parts
