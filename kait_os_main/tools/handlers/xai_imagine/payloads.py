"""xAI Imagine request payload builders.

This module owns xAI-specific schema normalization only.  HTTP execution,
credential lookup, and result projection stay in separate modules.
"""

from __future__ import annotations

import re
from typing import Any

from .media_inputs import (
    XAIInputValidationError,
    collect_image_inputs,
    collect_reference_image_inputs,
    first_image_input,
)

DEFAULT_IMAGE_MODEL = "grok-imagine-image-2.0"
GROK_IMAGE_2_MODEL = "grok-imagine-image-2.0"
DEFAULT_VIDEO_MODEL = "grok-imagine-video-1.5"
LEGACY_VIDEO_MODEL = "grok-imagine-video"
REFERENCE_VIDEO_MODEL = "grok-imagine-video-1.5"
IMAGE_GENERATIONS_PATH = "/images/generations"
IMAGE_EDITS_PATH = "/images/edits"
VIDEO_GENERATIONS_PATH = "/videos/generations"

VALID_IMAGE_ACTIONS = {"auto", "generate", "edit"}
VALID_VIDEO_MODES = {"auto", "text-to-video", "image-to-video", "reference-to-video"}
VALID_VIDEO_RESOLUTIONS = {"480p", "720p", "1080p"}
VALID_REFERENCE_VIDEO_RESOLUTIONS = {"480p", "720p"}
VALID_ASPECT_RATIOS = {
    "auto",
    "1:1",
    "16:9",
    "9:16",
    "4:3",
    "3:4",
    "3:2",
    "2:3",
    "2:1",
    "1:2",
    "19.5:9",
    "9:19.5",
    "20:9",
    "9:20",
}
VALID_RESPONSE_FORMATS = {"url", "b64_json"}
VALID_IMAGE_RESOLUTIONS = {"1k", "2k"}
VALID_IMAGE_QUALITIES = {"low", "medium"}
_PIXEL_RESOLUTION_PATTERN = re.compile(r"^(?P<width>[1-9][0-9]{1,4})[x×](?P<height>[1-9][0-9]{1,4})$", re.IGNORECASE)
_IMAGE_RESOLUTION_2K_PIXEL_THRESHOLD = 1024 * 2048
_IMAGE_ASPECT_RATIO_TOLERANCE = 0.05
DEFAULT_VIDEO_DURATION_SECONDS = 12
DEFAULT_VIDEO_RESOLUTION = "480p"
DEFAULT_ASPECT_RATIO = "16:9"
DEFAULT_POLL_INTERVAL_SECONDS = 5
DEFAULT_MAX_WAIT_SECONDS = 900
DEFAULT_REQUEST_TIMEOUT_SECONDS = 120.0


class XAIRequestValidationError(ValueError):
    def __init__(self, message: str, *, field: str, value: Any | None = None, allowed: Any | None = None) -> None:
        super().__init__(message)
        self.detail: dict[str, Any] = {"field": field}
        if value is not None:
            self.detail["value"] = value
        if allowed is not None:
            self.detail["allowed"] = allowed


def normalize_xai_params(params: dict[str, Any] | None) -> dict[str, Any]:
    normalized = dict(params or {})
    options = normalized.pop("options", None)
    if isinstance(options, dict):
        for key, value in options.items():
            normalized.setdefault(str(key), value)
    return normalized


def _require_prompt(params: dict[str, Any]) -> str:
    raw_prompt = params.get("prompt")
    if not isinstance(raw_prompt, str) or not raw_prompt.strip():
        raise XAIRequestValidationError("prompt is required", field="prompt", value=raw_prompt)
    return raw_prompt.strip()


def _string_param(params: dict[str, Any], field: str, *, default: str | None = None) -> str | None:
    value = params.get(field, default)
    if value in (None, ""):
        return default
    if not isinstance(value, str) or not value.strip():
        raise XAIRequestValidationError(f"{field} must be a non-empty string", field=field, value=value)
    return value.strip()


def _enum_param(params: dict[str, Any], field: str, *, allowed: set[str], default: str | None = None) -> str | None:
    value = _string_param(params, field, default=default)
    if value in (None, ""):
        return value
    if value not in allowed:
        raise XAIRequestValidationError(f"{field} must be one of {sorted(allowed)}", field=field, value=value, allowed=sorted(allowed))
    return value


def _int_param(
    params: dict[str, Any],
    field: str,
    *,
    default: int | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    value = params.get(field, default)
    if value in (None, ""):
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise XAIRequestValidationError(f"{field} must be an integer", field=field, value=value)
    if minimum is not None and value < minimum:
        raise XAIRequestValidationError(f"{field} must be >= {minimum}", field=field, value=value)
    if maximum is not None and value > maximum:
        raise XAIRequestValidationError(f"{field} must be <= {maximum}", field=field, value=value)
    return value


def _float_param(
    params: dict[str, Any],
    field: str,
    *,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    value = params.get(field, default)
    if value in (None, ""):
        return default
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise XAIRequestValidationError(f"{field} must be numeric", field=field, value=value)
    parsed = float(value)
    if minimum is not None and parsed < minimum:
        raise XAIRequestValidationError(f"{field} must be >= {minimum}", field=field, value=value)
    if maximum is not None and parsed > maximum:
        raise XAIRequestValidationError(f"{field} must be <= {maximum}", field=field, value=value)
    return parsed


def resolved_image_action(params: dict[str, Any], *, has_input_images: bool) -> str:
    action = _enum_param(params, "action", allowed=VALID_IMAGE_ACTIONS, default="auto") or "auto"
    if action == "auto":
        return "edit" if has_input_images else "generate"
    return action


def _image_model(params: dict[str, Any]) -> str:
    return _string_param(params, "model", default=DEFAULT_IMAGE_MODEL) or DEFAULT_IMAGE_MODEL


def _image_generation_quality(params: dict[str, Any], *, model: str) -> str | None:
    if model != GROK_IMAGE_2_MODEL:
        return None
    return _enum_param(params, "quality", allowed=VALID_IMAGE_QUALITIES, default="medium") or "medium"


def _reference_audio_inputs(params: dict[str, Any]) -> list[dict[str, str]]:
    raw = params.get("reference_audios")
    if raw in (None, ""):
        return []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    if len(items) > 3:
        raise XAIRequestValidationError(
            "reference_audios supports at most 3 preset voices",
            field="reference_audios",
            value=len(items),
            allowed=3,
        )
    normalized: list[dict[str, str]] = []
    for index, item in enumerate(items):
        voice_id = item.get("voice_id") if isinstance(item, dict) else item
        if not isinstance(voice_id, str) or not voice_id.strip():
            raise XAIRequestValidationError(
                "each reference_audios item must provide a non-empty voice_id",
                field=f"reference_audios[{index}].voice_id",
                value=voice_id,
            )
        normalized.append({"voice_id": voice_id.strip()})
    return normalized


def _requested_video_mode(params: dict[str, Any]) -> str:
    raw = _string_param(params, "mode", default="auto") or "auto"
    mode = raw.strip().lower().replace("_", "-")
    if mode not in VALID_VIDEO_MODES:
        raise XAIRequestValidationError(
            f"mode must be one of {sorted(VALID_VIDEO_MODES)}",
            field="mode",
            value=raw,
            allowed=sorted(VALID_VIDEO_MODES),
        )
    return mode


def _reject_video_edit_or_extension_fields(params: dict[str, Any]) -> None:
    conflicting = [
        field
        for field in ("video", "input_video", "video_url", "video_file_id", "edit_video", "extend_video")
        if params.get(field) not in (None, "", False, [])
    ]
    if conflicting:
        raise XAIRequestValidationError(
            "video generation cannot be combined with video editing or extension inputs",
            field=conflicting[0],
            value=params.get(conflicting[0]),
            allowed="use the dedicated video editing or extension endpoint",
        )


def _aspect_ratio_value(value: str) -> float:
    width, height = value.split(":", 1)
    return float(width) / float(height)


def _closest_supported_image_aspect_ratio(width: int, height: int) -> tuple[str, float]:
    pixel_ratio = width / height
    candidates = [value for value in VALID_ASPECT_RATIOS if value != "auto"]
    closest = min(candidates, key=lambda value: abs(pixel_ratio - _aspect_ratio_value(value)))
    relative_error = abs(pixel_ratio - _aspect_ratio_value(closest)) / _aspect_ratio_value(closest)
    return closest, relative_error


def _image_resolution_params(params: dict[str, Any]) -> tuple[str | None, str | None]:
    raw = _string_param(params, "resolution", default=None)
    if not raw:
        return None, None
    normalized = raw.strip().lower().replace(" ", "")
    if normalized in VALID_IMAGE_RESOLUTIONS:
        return normalized, None

    match = _PIXEL_RESOLUTION_PATTERN.fullmatch(normalized)
    if match is None:
        raise XAIRequestValidationError(
            "resolution must be 1k, 2k, or a pixel size such as 1024x2048 for xAI Imagine images",
            field="resolution",
            value=raw,
            allowed=["1k", "2k", "<width>x<height>"],
        )

    width = int(match.group("width"))
    height = int(match.group("height"))
    inferred_aspect_ratio, relative_error = _closest_supported_image_aspect_ratio(width, height)
    if relative_error > _IMAGE_ASPECT_RATIO_TOLERANCE:
        raise XAIRequestValidationError(
            "resolution pixel aspect ratio is not supported by xAI Imagine",
            field="resolution",
            value=raw,
            allowed=sorted(VALID_ASPECT_RATIOS - {"auto"}),
        )
    resolution = "2k" if width * height >= _IMAGE_RESOLUTION_2K_PIXEL_THRESHOLD else "1k"
    return resolution, inferred_aspect_ratio


def _image_shape_params(params: dict[str, Any]) -> tuple[str | None, str | None]:
    resolution, inferred_aspect_ratio = _image_resolution_params(params)
    requested_aspect_ratio = _enum_param(params, "aspect_ratio", allowed=VALID_ASPECT_RATIOS, default=None)
    if requested_aspect_ratio == "auto" and inferred_aspect_ratio:
        requested_aspect_ratio = inferred_aspect_ratio
    if requested_aspect_ratio and inferred_aspect_ratio and requested_aspect_ratio != inferred_aspect_ratio:
        raise XAIRequestValidationError(
            "aspect_ratio conflicts with the resolution pixel alias",
            field="aspect_ratio",
            value=requested_aspect_ratio,
            allowed=inferred_aspect_ratio,
        )
    return resolution, requested_aspect_ratio or inferred_aspect_ratio


def build_image_generation_payload(params: dict[str, Any]) -> dict[str, Any]:
    prompt = _require_prompt(params)
    model = _image_model(params)
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
    }
    quality = _image_generation_quality(params, model=model)
    if quality:
        payload["quality"] = quality
    n = _int_param(params, "n", default=None, minimum=1, maximum=10)
    if n is None:
        n = _int_param(params, "count", default=None, minimum=1, maximum=10)
    if n is not None:
        payload["n"] = n
    resolution, aspect_ratio = _image_shape_params(params)
    if aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    if resolution:
        payload["resolution"] = resolution
    response_format = _enum_param(params, "response_format", allowed=VALID_RESPONSE_FORMATS, default=None)
    if response_format:
        payload["response_format"] = response_format
    return payload


def build_image_edit_payload(params: dict[str, Any]) -> dict[str, Any]:
    prompt = _require_prompt(params)
    image_inputs = collect_image_inputs(params)
    if not image_inputs:
        raise XAIInputValidationError("image edit requires at least one input/reference image", field="image")
    payload: dict[str, Any] = {
        "model": _image_model(params),
        "prompt": prompt,
    }
    if len(image_inputs) == 1:
        payload["image"] = image_inputs[0]
    else:
        payload["images"] = image_inputs
    n = _int_param(params, "n", default=None, minimum=1, maximum=10)
    if n is not None:
        payload["n"] = n
    resolution, aspect_ratio = _image_shape_params(params)
    if aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    if resolution:
        payload["resolution"] = resolution
    response_format = _enum_param(params, "response_format", allowed=VALID_RESPONSE_FORMATS, default=None)
    if response_format:
        payload["response_format"] = response_format
    return payload


def _video_image_wire_input(image: dict[str, str]) -> dict[str, str]:
    if image.get("file_id"):
        return {"file_id": image["file_id"]}
    if image.get("url"):
        return {"url": image["url"]}
    return dict(image)


def build_video_generation_payload(params: dict[str, Any]) -> dict[str, Any]:
    prompt = _require_prompt(params)
    _reject_video_edit_or_extension_fields(params)
    duration = _int_param(params, "duration", default=None, minimum=1, maximum=15)
    if duration is None:
        duration = _int_param(params, "duration_seconds", default=DEFAULT_VIDEO_DURATION_SECONDS, minimum=1, maximum=15)
    aspect_ratio = _enum_param(params, "aspect_ratio", allowed=VALID_ASPECT_RATIOS, default=DEFAULT_ASPECT_RATIO)
    requested_mode = _requested_video_mode(params)
    image = first_image_input(params)
    reference_images = collect_reference_image_inputs(params)
    reference_audios = _reference_audio_inputs(params)

    if image is not None and (reference_images or reference_audios):
        raise XAIRequestValidationError(
            "image-to-video cannot be combined with reference-to-video inputs",
            field="mode",
            value={
                "image": True,
                "reference_image_count": len(reference_images),
                "reference_audio_count": len(reference_audios),
            },
            allowed="choose image-to-video or reference-to-video",
        )

    inferred_mode = "reference-to-video" if reference_images or reference_audios else ("image-to-video" if image else "text-to-video")
    mode = inferred_mode if requested_mode == "auto" else requested_mode
    if mode != inferred_mode:
        raise XAIRequestValidationError(
            f"mode={mode} does not match the supplied video inputs ({inferred_mode})",
            field="mode",
            value=mode,
            allowed=inferred_mode,
        )

    model = _string_param(params, "model", default=DEFAULT_VIDEO_MODEL) or DEFAULT_VIDEO_MODEL
    if mode == "reference-to-video" and model != REFERENCE_VIDEO_MODEL:
        raise XAIRequestValidationError(
            f"reference-to-video requires model={REFERENCE_VIDEO_MODEL}",
            field="model",
            value=model,
            allowed=REFERENCE_VIDEO_MODEL,
        )
    resolution_allowed = (
        VALID_REFERENCE_VIDEO_RESOLUTIONS
        if mode == "reference-to-video" or model != REFERENCE_VIDEO_MODEL
        else VALID_VIDEO_RESOLUTIONS
    )
    resolution = _enum_param(params, "resolution", allowed=resolution_allowed, default=DEFAULT_VIDEO_RESOLUTION)

    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "duration": duration,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
    }
    if image is not None:
        payload["image"] = _video_image_wire_input(image)
    if reference_images:
        payload["reference_images"] = [_video_image_wire_input(item) for item in reference_images]
    if reference_audios:
        payload["reference_audios"] = reference_audios
    return payload


def request_timeout_seconds(params: dict[str, Any]) -> float:
    return _float_param(
        params,
        "request_timeout_seconds",
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS,
        minimum=1,
        maximum=1800,
    )


def poll_interval_seconds(params: dict[str, Any]) -> int:
    return _int_param(
        params,
        "poll_interval_seconds",
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        minimum=1,
        maximum=60,
    ) or DEFAULT_POLL_INTERVAL_SECONDS


def max_wait_seconds(params: dict[str, Any]) -> int:
    return _int_param(
        params,
        "max_wait_seconds",
        default=DEFAULT_MAX_WAIT_SECONDS,
        minimum=10,
        maximum=3600,
    ) or DEFAULT_MAX_WAIT_SECONDS


def should_wait_for_completion(params: dict[str, Any]) -> bool:
    value = params.get("wait_for_completion", True)
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off"}
    return bool(value)


__all__ = [
    "DEFAULT_IMAGE_MODEL",
    "DEFAULT_VIDEO_MODEL",
    "LEGACY_VIDEO_MODEL",
    "REFERENCE_VIDEO_MODEL",
    "IMAGE_EDITS_PATH",
    "IMAGE_GENERATIONS_PATH",
    "VIDEO_GENERATIONS_PATH",
    "XAIRequestValidationError",
    "build_image_edit_payload",
    "build_image_generation_payload",
    "build_video_generation_payload",
    "VALID_VIDEO_MODES",
    "max_wait_seconds",
    "normalize_xai_params",
    "poll_interval_seconds",
    "request_timeout_seconds",
    "resolved_image_action",
    "should_wait_for_completion",
]
