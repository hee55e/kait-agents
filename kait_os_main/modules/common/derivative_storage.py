from __future__ import annotations

_DEFAULT_FORMAT_ALIASES = {
    "jpg": "jpeg",
}

_ALLOWED_IMAGE_DERIVATIVE_FORMATS = {"webp", "png", "jpeg"}
_IMAGE_DERIVATIVE_MIME_TYPES = {
    "webp": "image/webp",
    "png": "image/png",
    "jpeg": "image/jpeg",
}

DEFAULT_IMAGE_THUMB_MAX_EDGE = 512
DEFAULT_IMAGE_THUMB_FORMAT = "webp"
DEFAULT_VIDEO_POSTER_MAX_EDGE = 512
DEFAULT_VIDEO_POSTER_FORMAT = "webp"
DEFAULT_AUDIO_WAVEFORM_WIDTH = 1024
DEFAULT_AUDIO_WAVEFORM_HEIGHT = 256
DEFAULT_AUDIO_WAVEFORM_FORMAT = "png"
DEFAULT_AUDIO_COVER_MAX_EDGE = 1024
DEFAULT_AUDIO_COVER_FORMAT = "png"


def normalize_derivative_image_format(output_format: str | None, *, default: str) -> str:
    normalized = str(output_format or default).strip().lower() or default
    normalized = _DEFAULT_FORMAT_ALIASES.get(normalized, normalized)
    return normalized if normalized in _ALLOWED_IMAGE_DERIVATIVE_FORMATS else default


def derivative_image_mime_type(output_format: str | None, *, default: str) -> str:
    normalized = normalize_derivative_image_format(output_format, default=default)
    return _IMAGE_DERIVATIVE_MIME_TYPES[normalized]


def build_derivative_prefix(media_type: str, asset_id: str) -> str:
    return f"derivatives/{str(media_type).strip().lower()}/{asset_id}/"


def build_image_thumbnail_key(image_id: str, *, max_edge: int, output_format: str) -> str:
    normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_IMAGE_THUMB_FORMAT)
    return f"{build_derivative_prefix('image', image_id)}thumbnail/{int(max_edge)}.{normalized_format}"


def build_video_poster_key(video_id: str, *, max_edge: int, output_format: str) -> str:
    normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_VIDEO_POSTER_FORMAT)
    return f"{build_derivative_prefix('video', video_id)}poster/{int(max_edge)}.{normalized_format}"


def build_audio_waveform_key(audio_id: str, *, max_width: int, height: int, output_format: str) -> str:
    normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_AUDIO_WAVEFORM_FORMAT)
    return f"{build_derivative_prefix('audio', audio_id)}waveform/{int(max_width)}x{int(height)}.{normalized_format}"


def build_audio_cover_key(audio_id: str, *, max_edge: int, output_format: str) -> str:
    normalized_format = normalize_derivative_image_format(output_format, default=DEFAULT_AUDIO_COVER_FORMAT)
    return f"{build_derivative_prefix('audio', audio_id)}cover/{int(max_edge)}.{normalized_format}"


__all__ = [
    "DEFAULT_AUDIO_COVER_FORMAT",
    "DEFAULT_AUDIO_COVER_MAX_EDGE",
    "DEFAULT_AUDIO_WAVEFORM_FORMAT",
    "DEFAULT_AUDIO_WAVEFORM_HEIGHT",
    "DEFAULT_AUDIO_WAVEFORM_WIDTH",
    "DEFAULT_IMAGE_THUMB_FORMAT",
    "DEFAULT_IMAGE_THUMB_MAX_EDGE",
    "DEFAULT_VIDEO_POSTER_FORMAT",
    "DEFAULT_VIDEO_POSTER_MAX_EDGE",
    "build_audio_cover_key",
    "build_audio_waveform_key",
    "build_derivative_prefix",
    "build_image_thumbnail_key",
    "build_video_poster_key",
    "derivative_image_mime_type",
    "normalize_derivative_image_format",
]
