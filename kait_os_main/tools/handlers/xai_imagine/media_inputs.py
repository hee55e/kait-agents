"""Input normalization for xAI Imagine media handlers."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Iterable

from kait_os_main.core.common.utils import get_attachment_content, get_attachment_mime_type

IMAGE_MIME_PREFIX = "image/"
DEFAULT_IMAGE_MIME_TYPE = "image/png"
MAX_XAI_IMAGE_EDIT_INPUTS = 3
MAX_XAI_VIDEO_REFERENCE_IMAGES = 7
# Backward-compatible public constant for the image generation/editing family.
MAX_XAI_IMAGE_INPUTS = MAX_XAI_IMAGE_EDIT_INPUTS

_IMAGE_EDIT_INPUT_KEYS = (
    "images",
    "image",
    "input_images",
    "input_image",
    "reference_images",
    "references",
    "source_images",
)
_VIDEO_PRIMARY_IMAGE_KEYS = ("image", "input_image")
_VIDEO_REFERENCE_IMAGE_KEYS = ("reference_images", "references", "source_images")


class XAIInputValidationError(ValueError):
    def __init__(self, message: str, *, field: str, value: Any | None = None) -> None:
        super().__init__(message)
        self.detail = {"field": field}
        if value is not None:
            self.detail["value"] = value


def _as_list(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [item for item in value if item not in (None, "")]
    return [value]


def _looks_like_base64(value: str) -> bool:
    text = value.strip()
    if not text or text.startswith(("http://", "https://", "data:")):
        return False
    if any(ch.isspace() for ch in text):
        return False
    try:
        base64.b64decode(text, validate=True)
        return True
    except Exception:
        return False


def _data_url_from_content(content: str, *, mime_type: str = DEFAULT_IMAGE_MIME_TYPE) -> str:
    text = content.strip()
    if text.startswith("data:"):
        return text
    if _looks_like_base64(text):
        return f"data:{mime_type};base64,{text}"
    return text


def _ref_value(ref: Any) -> str | None:
    if isinstance(ref, dict):
        for key in (
            "url",
            "image_url",
            "canonical_url",
            "source_url",
            "file_url",
            "value",
            "reference",
            "content",
        ):
            value = ref.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        content = get_attachment_content(ref)
        if isinstance(content, str) and content.strip():
            return content.strip()
        return None
    if isinstance(ref, str) and ref.strip():
        return ref.strip()
    return None


def _ref_mime(ref: Any) -> str:
    if isinstance(ref, dict):
        mime = get_attachment_mime_type(ref, default="")
        if isinstance(mime, str) and mime.strip():
            return mime.strip().split(";", 1)[0]
    return DEFAULT_IMAGE_MIME_TYPE


def _public_or_data_image_url(ref: Any) -> str | None:
    value = _ref_value(ref)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.startswith(("http://", "https://", "data:")):
        return text
    mime_type = _ref_mime(ref)
    if _looks_like_base64(text):
        return _data_url_from_content(text, mime_type=mime_type)
    path = Path(text)
    if path.exists() and path.is_file():
        data = base64.b64encode(path.read_bytes()).decode("utf-8")
        return f"data:{mime_type};base64,{data}"
    return None


def _ref_file_id(ref: Any) -> str | None:
    """Return an xAI Files API ``file_id`` without treating it as a local asset."""

    if isinstance(ref, dict):
        raw = ref.get("file_id")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    value = _ref_value(ref)
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith("file_") and not Path(candidate).exists():
            return candidate
    return None


def image_object_from_ref(ref: Any) -> dict[str, str] | None:
    image_url = _public_or_data_image_url(ref)
    if image_url:
        return {"url": image_url, "type": "image_url"}
    file_id = _ref_file_id(ref)
    if file_id:
        return {"file_id": file_id}
    return None


def collect_image_refs(params: dict[str, Any], *, keys: Iterable[str] | None = None) -> list[Any]:
    refs: list[Any] = []
    for key in keys or _IMAGE_EDIT_INPUT_KEYS:
        refs.extend(_as_list(params.get(key)))
    return refs


def collect_image_inputs(
    params: dict[str, Any],
    *,
    field: str = "images",
    keys: Iterable[str] | None = None,
    maximum: int = MAX_XAI_IMAGE_EDIT_INPUTS,
) -> list[dict[str, str]]:
    raw_refs = collect_image_refs(params, keys=keys)
    image_inputs = [item for item in (image_object_from_ref(ref) for ref in raw_refs) if item]
    if len(image_inputs) > maximum:
        raise XAIInputValidationError(
            f"xAI Imagine supports at most {maximum} {field}",
            field=field,
            value=len(image_inputs),
        )
    return image_inputs


def first_image_input(params: dict[str, Any]) -> dict[str, str] | None:
    image_inputs = collect_image_inputs(
        params,
        field="image",
        keys=_VIDEO_PRIMARY_IMAGE_KEYS,
        maximum=1,
    )
    return image_inputs[0] if image_inputs else None


def collect_reference_image_inputs(params: dict[str, Any]) -> list[dict[str, str]]:
    raw_refs: list[Any] = []
    for key in _VIDEO_REFERENCE_IMAGE_KEYS:
        value = params.get(key)
        if value in (None, "", []):
            continue
        raw_refs.extend(list(value) if isinstance(value, (list, tuple)) else [value])
    image_inputs = [item for item in (image_object_from_ref(ref) for ref in raw_refs) if item]
    if len(image_inputs) != len(raw_refs):
        raise XAIInputValidationError(
            "each reference_images item must resolve to a public/data image URL or xAI file_id",
            field="reference_images",
            value={"provided": len(raw_refs), "resolved": len(image_inputs)},
        )
    if len(image_inputs) > MAX_XAI_VIDEO_REFERENCE_IMAGES:
        raise XAIInputValidationError(
            f"xAI Imagine supports at most {MAX_XAI_VIDEO_REFERENCE_IMAGES} reference_images",
            field="reference_images",
            value=len(image_inputs),
        )
    return image_inputs


__all__ = [
    "MAX_XAI_IMAGE_EDIT_INPUTS",
    "MAX_XAI_IMAGE_INPUTS",
    "MAX_XAI_VIDEO_REFERENCE_IMAGES",
    "XAIInputValidationError",
    "collect_image_inputs",
    "collect_image_refs",
    "collect_reference_image_inputs",
    "first_image_input",
    "image_object_from_ref",
]
