from __future__ import annotations

import base64
import binascii
import hashlib
import io
import math
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from kait_os_main.utils.text_coercion import coerce_optional_text

_SCREENSHOT_ROOT_REL = Path("browser/screenshots")
_FILES_URL_PREFIX = "/files/"
_VIEWPORT_FRAME_SCHEMA_VERSION = "viewport_frame.v1"


@lru_cache(maxsize=1)
def _files_root() -> Path:
    from kait_os_main.core.config import Config

    root = Path(Config.FILES_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


@lru_cache(maxsize=1)
def _screenshot_root() -> Path:
    root = _files_root() / _SCREENSHOT_ROOT_REL
    root.mkdir(parents=True, exist_ok=True)
    return root


def _file_path_to_files_url(path: Path) -> str | None:
    try:
        relative = path.resolve().relative_to(_files_root())
    except ValueError:
        return None
    return f"{_FILES_URL_PREFIX}{relative.as_posix()}"


def _safe_session_id(session_id: str) -> str:
    normalized = "".join(
        char if char.isalnum() or char in "._-" else "-"
        for char in str(session_id or "").strip()
    )
    return normalized.strip("-") or "browser-session"


@lru_cache(maxsize=256)
def _session_screenshot_dir(session_id: str) -> Path:
    session_dir = _screenshot_root() / _safe_session_id(session_id)
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def _extension_for_mime_type(mime_type: str) -> str:
    if mime_type == "image/jpeg":
        return ".jpg"
    if mime_type == "image/webp":
        return ".webp"
    return ".png"


def _build_screenshot_path(session_id: str, mime_type: str) -> Path:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    session_dir = _session_screenshot_dir(session_id)
    return session_dir / f"{timestamp}{_extension_for_mime_type(mime_type)}"


def _positive_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        return None
    return resolved if resolved > 0 else None


def _positive_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        resolved = float(value)
    except (TypeError, ValueError):
        return None
    return resolved if resolved > 0 else None


def _clone_json_like(value: Any) -> Any:
    """Clone browser public JSON owners without broad deepcopy side effects."""

    if isinstance(value, dict):
        return {str(key): _clone_json_like(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone_json_like(item) for item in value]
    return value


def _image_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            width, height = image.size
        if width > 0 and height > 0:
            return int(width), int(height)
    except Exception:
        return None
    return None


def _resize_image_bytes(image_bytes: bytes, *, width: int, height: int, mime_type: str) -> bytes:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            resized = image.resize((int(width), int(height)), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            fmt = "JPEG" if mime_type == "image/jpeg" else "WEBP" if mime_type == "image/webp" else "PNG"
            resized.save(output, format=fmt)
            return output.getvalue()
    except Exception:
        return image_bytes


def _normalized_coordinate_space(
    *,
    image_width: int | None,
    image_height: int | None,
    original_width: int | None,
    original_height: int | None,
    coordinate_space: dict[str, Any] | None,
) -> dict[str, Any] | None:
    width = image_width
    height = image_height
    if isinstance(coordinate_space, dict):
        width = _positive_int(coordinate_space.get("viewport_width")) or _positive_int(coordinate_space.get("width")) or width
        height = _positive_int(coordinate_space.get("viewport_height")) or _positive_int(coordinate_space.get("height")) or height
    if width is None or height is None:
        return None
    payload = dict(coordinate_space or {})
    coordinate_system = str(payload.get("coordinate_system") or payload.get("type") or "viewport_css_px")
    payload.update(
        {
            "type": "viewport_coordinate_space" if coordinate_space else "image_coordinate_space",
            "coordinate_system": coordinate_system,
            "unit": payload.get("unit") or ("css_px" if coordinate_space else "image_px"),
            "origin": payload.get("origin") or "top_left",
            "width": int(width),
            "height": int(height),
            "viewport_width": int(width),
            "viewport_height": int(height),
            "image_width": int(image_width or width),
            "image_height": int(image_height or height),
        }
    )
    if original_width and original_height:
        payload["original_image_width"] = int(original_width)
        payload["original_image_height"] = int(original_height)
    payload["screenshot_width"] = int(image_width or width)
    payload["screenshot_height"] = int(image_height or height)
    # A full-surface screenshot is not always a resized render of the action space: the
    # page's own scrollbar can occupy a strip at the edge, so the image is wider than the
    # content box while image pixels and CSS pixels stay 1:1 (measured 2026-12-02: image
    # 836 px, content 821 px, 15 px scrollbar; a hover probe confirmed action coordinates
    # are identity). Dividing viewport_width by image_width then invents a 0.982 "scale"
    # that moves a click one cell left near the right edge.
    #
    # The producer's 1:1 claim is only admissible when the image actually COVERS the action
    # space. An image narrower than the action space cannot be 1:1 with it under any
    # interpretation, so a contradictory claim must not be trusted: compute the truthful
    # mapping instead (a downscaled capture is a real resize, not edge chrome).
    resized = bool(
        original_width
        and original_height
        and (original_width != image_width or original_height != image_height)
    )
    producer_1_to_1 = payload.get("image_is_1_to_1_with_ai_viewport") is True
    image_covers_action_space = bool(
        image_width
        and image_height
        and int(image_width) >= int(width)
        and int(image_height) >= int(height)
    )
    if producer_1_to_1 and image_covers_action_space and not resized:
        payload["pixel_to_action_scale_x"] = 1.0
        payload["pixel_to_action_scale_y"] = 1.0
        payload["action_to_pixel_scale_x"] = 1.0
        payload["action_to_pixel_scale_y"] = 1.0
    else:
        payload["pixel_to_action_scale_x"] = (float(width) / float(image_width)) if image_width else 1.0
        payload["pixel_to_action_scale_y"] = (float(height) / float(image_height)) if image_height else 1.0
        payload["action_to_pixel_scale_x"] = (float(image_width) / float(width)) if width and image_width else 1.0
        payload["action_to_pixel_scale_y"] = (float(image_height) / float(height)) if height and image_height else 1.0
    image_is_1_to_1 = payload["pixel_to_action_scale_x"] == 1.0 and payload["pixel_to_action_scale_y"] == 1.0
    payload["is_1_to_1"] = image_is_1_to_1
    payload["image_is_1_to_1_with_ai_viewport"] = image_is_1_to_1
    return payload


def _source_identity_from_extra(extra: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(extra, dict):
        return {}
    source_identity = extra.get("source_identity")
    return dict(source_identity) if isinstance(source_identity, dict) else {}


def _source_identity_value(extra: dict[str, Any] | None, *keys: str) -> str | None:
    source_identity = _source_identity_from_extra(extra)
    for key in keys:
        value = coerce_optional_text(source_identity.get(key))
        if value:
            return value
    if isinstance(extra, dict):
        for key in keys:
            value = coerce_optional_text(extra.get(key))
            if value:
                return value
    return None


def _frame_coordinate_space_name(normalized_coordinate_space: dict[str, Any] | None, *, source: str) -> str:
    if not isinstance(normalized_coordinate_space, dict):
        return "image_pixel"
    raw = str(
        normalized_coordinate_space.get("coordinate_space")
        or normalized_coordinate_space.get("coordinateSystem")
        or normalized_coordinate_space.get("coordinate_system")
        or normalized_coordinate_space.get("type")
        or ""
    ).strip().lower()
    if raw in {"viewport_css_px", "browser_css_viewport", "browser_cdp_viewport", "ai_browser_viewport_css_px"}:
        return "browser_css_viewport" if source != "browser_use" else "browser_cdp_viewport"
    if raw in {"dom_client", "browser_dom_client_rect"}:
        return "browser_dom_client_rect"
    if raw in {"image_coordinate_space", "image_pixel", "image_px"}:
        return "image_pixel"
    return raw or "browser_css_viewport"


def _viewport_size(width: int | None, height: int | None, *, unit: str) -> dict[str, Any] | None:
    if width is None or height is None:
        return None
    return {"width": int(width), "height": int(height), "unit": unit}


def _viewport_rect(
    *,
    width: int | None,
    height: int | None,
    coordinate_space: str,
    frame_id: str,
    unit: str,
) -> dict[str, Any] | None:
    if width is None or height is None:
        return None
    return {
        "x": 0,
        "y": 0,
        "width": int(width),
        "height": int(height),
        "coordinate_space": coordinate_space,
        "frame_id": frame_id,
        "unit": unit,
    }


def _artifact_frame_id(*, session_id: str, source: str, path: Path, image_bytes: bytes) -> str:
    # frame_id is an observation/capture identity, not the browser/session/attachment id.
    digest = hashlib.sha256(image_bytes).hexdigest()[:12]
    safe_source = _safe_session_id(source)
    return f"viewport-frame:{safe_source}:{_safe_session_id(session_id)}:{path.stem}:{digest}"


def _build_viewport_frame_metadata(
    *,
    session_id: str,
    source: str,
    path: Path,
    image_bytes: bytes,
    image_width: int | None,
    image_height: int | None,
    original_width: int | None,
    original_height: int | None,
    normalized_coordinate_space: dict[str, Any] | None,
    extra: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if image_width is None or image_height is None:
        return None

    frame_id = _artifact_frame_id(session_id=session_id, source=source, path=path, image_bytes=image_bytes)
    resized = bool(original_width and original_height and (original_width != image_width or original_height != image_height))
    coordinate_space_name = _frame_coordinate_space_name(normalized_coordinate_space, source=source)
    viewport_width = _positive_int((normalized_coordinate_space or {}).get("viewport_width")) or _positive_int((normalized_coordinate_space or {}).get("width")) or image_width
    viewport_height = _positive_int((normalized_coordinate_space or {}).get("viewport_height")) or _positive_int((normalized_coordinate_space or {}).get("height")) or image_height
    action_mapping_required = viewport_width != image_width or viewport_height != image_height
    parent_frame_id = f"{frame_id}:source" if resized or action_mapping_required else None
    viewport_id = _source_identity_value(extra, "viewport_id") or session_id
    target_id = _source_identity_value(extra, "target_id") or coerce_optional_text((normalized_coordinate_space or {}).get("target_id"))
    surface_id = _source_identity_value(extra, "surface_id") or target_id
    slot_type = _source_identity_value(extra, "slot_type")
    if slot_type is None:
        slot_type = "chromium_browser" if source == "chromium_attached" else "browser_use" if source == "browser_use" else "browser"
    runtime_owner = _source_identity_value(extra, "runtime_owner", "runtime_mode") or source
    created_at = datetime.now(UTC).isoformat()
    unit = str((normalized_coordinate_space or {}).get("unit") or "css_px")

    metadata: dict[str, Any] = {
        "schema_version": _VIEWPORT_FRAME_SCHEMA_VERSION,
        "frame_id": frame_id,
        "basis_frame_id": frame_id,
        "viewport_id": viewport_id,
        "viewport_session_id": session_id,
        "slot_type": slot_type,
        "runtime_owner": runtime_owner,
        "coordinate_space": coordinate_space_name,
        "origin": "top_left",
        "axis": {"x": "right", "y": "down"},
        "logical_size": _viewport_size(viewport_width, viewport_height, unit=unit if unit != "image_px" else "px"),
        "image_size": _viewport_size(image_width, image_height, unit="px"),
        "capture_rect": _viewport_rect(
            width=image_width,
            height=image_height,
            coordinate_space="image_pixel",
            frame_id=frame_id,
            unit="px",
        ),
        "action_rect": _viewport_rect(
            width=viewport_width,
            height=viewport_height,
            coordinate_space=coordinate_space_name,
            frame_id=frame_id,
            unit=unit if unit != "image_px" else "px",
        ),
        "created_at": created_at,
        "source": "browser_screenshot",
        "source_detail": {
            "runtime_source": source,
            "artifact_path": str(path),
            "coordinate_space": _clone_json_like(normalized_coordinate_space or {}),
        },
        "transforms": [],
        "extensions": {"browser": {"source": source}},
    }
    if parent_frame_id:
        metadata["parent_frame_id"] = parent_frame_id
        if resized:
            transform_method = "resize_to_browser_action_space"
            transform_scale_x = (float(image_width) / float(original_width)) if original_width else 1.0
            transform_scale_y = (float(image_height) / float(original_height)) if original_height else 1.0
        else:
            transform_method = "map_image_pixels_to_browser_action_space"
            transform_scale_x = (float(viewport_width) / float(image_width)) if image_width else 1.0
            transform_scale_y = (float(viewport_height) / float(image_height)) if image_height else 1.0
        metadata["transforms"].append(
            {
                "from_frame_id": parent_frame_id,
                "to_frame_id": frame_id,
                "from_coordinate_space": "image_pixel",
                "to_coordinate_space": coordinate_space_name,
                "method": transform_method,
                "confidence": "measured",
                "scale_x": transform_scale_x,
                "scale_y": transform_scale_y,
            }
        )
        if original_width and original_height:
            metadata["source_detail"]["original_image_size"] = {"width": int(original_width), "height": int(original_height), "unit": "px"}
    if surface_id:
        metadata["surface_id"] = surface_id
    if target_id:
        metadata["target_id"] = target_id
    if viewport_width is not None and viewport_height is not None:
        rect = _viewport_rect(
            width=viewport_width,
            height=viewport_height,
            coordinate_space=coordinate_space_name,
            frame_id=frame_id,
            unit=unit if unit != "image_px" else "px",
        )
        if rect is not None:
            metadata["content_rect"] = _clone_json_like(rect)
            metadata["visible_rect"] = _clone_json_like(rect)
    for source_key, target_key in (
        ("device_scale_factor", "device_scale_factor"),
        ("page_scale_factor", "page_scale_factor"),
        ("browser_zoom_factor", "zoom_factor"),
        ("zoom_factor", "zoom_factor"),
    ):
        value = _positive_float((normalized_coordinate_space or {}).get(source_key))
        if value is not None:
            metadata[target_key] = value
    for key in ("current_url", "current_title", "page_width", "page_height", "scroll_x", "scroll_y"):
        value = (normalized_coordinate_space or {}).get(key)
        if value not in (None, ""):
            metadata["source_detail"][key] = value
    source_identity = _source_identity_from_extra(extra)
    if source_identity:
        metadata["source_detail"]["source_identity"] = _clone_json_like(source_identity)
    return metadata


def _attach_viewport_frame_to_segment(segment: dict[str, Any], viewport_frame: dict[str, Any] | None) -> None:
    if not isinstance(viewport_frame, dict):
        return
    segment["frame_id"] = viewport_frame["frame_id"]
    segment["basis_frame_id"] = viewport_frame["basis_frame_id"]
    segment["viewport_frame"] = _clone_json_like(viewport_frame)


def materialize_browser_screenshot_bytes(
    *,
    session_id: str,
    image_bytes: bytes,
    mime_type: str = "image/png",
    source: str,
    url: str | None = None,
    title: str | None = None,
    extra: dict[str, Any] | None = None,
    coordinate_space: dict[str, Any] | None = None,
    resize_to_coordinate_space: bool = True,
) -> dict[str, Any]:
    original_dimensions = _image_dimensions(image_bytes)
    original_width = original_dimensions[0] if original_dimensions else None
    original_height = original_dimensions[1] if original_dimensions else None
    target_width = _positive_int((coordinate_space or {}).get("viewport_width")) or _positive_int((coordinate_space or {}).get("width"))
    target_height = _positive_int((coordinate_space or {}).get("viewport_height")) or _positive_int((coordinate_space or {}).get("height"))
    if (
        resize_to_coordinate_space
        and target_width
        and target_height
        and original_width
        and original_height
        and (original_width != target_width or original_height != target_height)
    ):
        image_bytes = _resize_image_bytes(image_bytes, width=target_width, height=target_height, mime_type=mime_type)

    image_dimensions = _image_dimensions(image_bytes)
    image_width = image_dimensions[0] if image_dimensions else target_width or original_width
    image_height = image_dimensions[1] if image_dimensions else target_height or original_height
    normalized_coordinate_space = _normalized_coordinate_space(
        image_width=image_width,
        image_height=image_height,
        original_width=original_width,
        original_height=original_height,
        coordinate_space=coordinate_space,
    )
    screenshot_path = _build_screenshot_path(session_id, mime_type)
    screenshot_path.write_bytes(image_bytes)
    file_uri = screenshot_path.resolve().as_uri()
    files_url = _file_path_to_files_url(screenshot_path)
    image_url = files_url or file_uri
    viewport_frame = _build_viewport_frame_metadata(
        session_id=session_id,
        source=source,
        path=screenshot_path,
        image_bytes=image_bytes,
        image_width=image_width,
        image_height=image_height,
        original_width=original_width,
        original_height=original_height,
        normalized_coordinate_space=normalized_coordinate_space,
        extra=extra,
    )
    image_segment: dict[str, Any] = {
        "type": "image_url",
        "image_url": {"url": image_url, "detail": "auto"},
        "mime_type": mime_type,
    }
    file_segment: dict[str, Any] = {
        "type": "image_url",
        "image_url": {"url": image_url},
        "mime_type": mime_type,
    }
    if image_width is not None and image_height is not None:
        image_segment.update({"width": int(image_width), "height": int(image_height)})
        file_segment.update({"width": int(image_width), "height": int(image_height)})
    if normalized_coordinate_space is not None:
        image_segment["coordinate_space"] = _clone_json_like(normalized_coordinate_space)
        file_segment["coordinate_space"] = _clone_json_like(normalized_coordinate_space)
    _attach_viewport_frame_to_segment(image_segment, viewport_frame)
    _attach_viewport_frame_to_segment(file_segment, viewport_frame)
    payload: dict[str, Any] = {
        "path": str(screenshot_path),
        "saved": str(screenshot_path),
        "file_uri": file_uri,
        "files_url": files_url,
        "mime_type": mime_type,
        "media_type": mime_type,
        "size": len(image_bytes),
        "size_bytes": len(image_bytes),
        "source": source,
        "width": image_width,
        "height": image_height,
        "coordinate_space": _clone_json_like(normalized_coordinate_space),
        "content": [image_segment],
        "output_segments": [file_segment],
    }
    if viewport_frame is not None:
        payload["frame_id"] = viewport_frame["frame_id"]
        payload["basis_frame_id"] = viewport_frame["basis_frame_id"]
        payload["viewport_frame"] = _clone_json_like(viewport_frame)
    if original_width and original_height and (original_width != image_width or original_height != image_height):
        payload["original_width"] = original_width
        payload["original_height"] = original_height
        payload["resized_to_coordinate_space"] = True
    if url:
        payload["url"] = url
    if title:
        payload["title"] = title
    if extra:
        payload.update(extra)
    return payload


# Bound both decoded input and output allocations; region capture is not a full-page export.
_BROWSER_REGION_MAX_PIXELS = 32_000_000
# The multimodal boundary (core/common/handlers/multimodal_parts) shrinks any image
# whose long edge passes this, which would make the region's reported scale a lie.
BROWSER_MODEL_IMAGE_MAX_LONG_EDGE = 2048
_BROWSER_REGION_MAX_SOURCE_BYTES = 128 * 1024 * 1024


def _region_finite_number(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Browser screenshot {name} must be a finite number")
    try:
        resolved = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"Browser screenshot {name} must be a finite number") from exc
    if not math.isfinite(resolved):
        raise ValueError(f"Browser screenshot {name} must be a finite number")
    return resolved


def _region_source_path(session_id: str, payload: dict[str, Any]) -> Path:
    """Only a canonical, same-session screenshot can be used as a pixel source."""
    frame = payload.get("viewport_frame")
    if (
        not isinstance(frame, dict)
        or frame.get("viewport_session_id") != session_id
        or not frame.get("frame_id")
        or frame.get("frame_id") != payload.get("frame_id")
    ):
        raise ValueError("Browser screenshot session ownership is missing or mismatched")
    if frame.get("basis_frame_id") != frame.get("frame_id") or payload.get("overview_only"):
        raise ValueError("Browser screenshot region requires an original viewport artifact")
    raw_path = payload.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError("Browser screenshot session artifact path is missing")
    # Do not call the directory-creating cache with an unvalidated session/path.
    safe_session = _safe_session_id(session_id)
    root = _files_root() / _SCREENSHOT_ROOT_REL
    if root.resolve() != root or root.is_symlink():
        raise ValueError("Browser screenshot root has redirected session ownership")
    session_dir = root / safe_session
    path = Path(raw_path)
    if (
        safe_session in {".", ".."}
        or not path.is_absolute()
        or session_dir.resolve().parent != root
        or session_dir.is_symlink()
        or path.is_symlink()
        or path.resolve().parent != session_dir.resolve()
        or path.parent != session_dir
        or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}
    ):
        raise ValueError("Browser screenshot path must have exact session directory ownership")
    source_detail = frame.get("source_detail") or {}
    if not isinstance(source_detail, dict) or source_detail.get("artifact_path") != raw_path:
        raise ValueError("Browser screenshot path does not match its session frame ownership")
    if payload.get("saved", raw_path) != raw_path:
        raise ValueError("Browser screenshot saved path does not match its session ownership")
    if not path.is_file():
        raise ValueError("Browser screenshot session artifact does not exist")
    if path.stat().st_size > _BROWSER_REGION_MAX_SOURCE_BYTES:
        raise ValueError("Browser screenshot source exceeds the byte limit")
    return path


class BrowserScreenshotRegionError(ValueError):
    """A region request that cannot be honoured exactly, with its own recovery.

    Each subclass owns the error code and the one sentence that tells the caller
    what to change; the runtime adapters only forward it.
    """

    error_code = "browser_screenshot_region_failed"
    next_action = "capture_without_clip"
    safe_retry = True
    # A plain clip/scale request reads pixels and touches nothing. An element
    # capture scrolls first, so the ROUTE owns this fact, not the error kind:
    # the same refusal is honest either way only because the route marks it.
    side_effect_started = False
    hint = "Take the screenshot without clip/scale."

    def mark_element_route(self) -> None:
        """Record that this refusal was raised while serving an element capture.

        That route scrolls the element into view before it captures, so by the
        time any of these refusals can be raised the page has already moved - in
        ``user_chrome`` that is the Owner's own tab.
        """

        self.side_effect_started = True

    def to_failure_payload(self) -> dict[str, object]:
        return {
            "error_code": self.error_code,
            "error": str(self),
            "side_effect_started": self.side_effect_started,
            "recovery": {"next_action": self.next_action, "safe_retry": self.safe_retry, "hint": self.hint},
        }


class BrowserScreenshotRegionViewportUnavailableError(BrowserScreenshotRegionError):
    """This capture reports no usable DOM viewport to map clip/scale against.

    The visible runtime publishes the guest's DOM input viewport with each capture; a
    hidden or minimized browser window cannot be measured and reports zero. Cropping or
    rescaling against an unknown viewport would silently return the wrong pixels, so the
    region request fails closed while a plain screenshot still works.
    """

    error_code = "browser_screenshot_region_viewport_unavailable"
    next_action = "show_the_browser_window_then_retry_or_capture_without_clip"
    hint = (
        "The browser window is hidden or minimized, so its DOM viewport cannot be measured. "
        "Show the window, or take the screenshot without clip/scale."
    )


class BrowserScreenshotRegionOversizedError(BrowserScreenshotRegionError):
    """The requested region would be shrunk again before the model ever saw it.

    The multimodal boundary bounds every image to a 2048 px long edge. Returning a
    larger region would mean the reported pixels-per-CSS-px no longer describes the
    image that actually arrives, so the request is refused instead of silently
    describing an image the model does not have.
    """

    error_code = "browser_screenshot_region_too_large"
    next_action = "retry_with_a_smaller_clip_or_scale"
    hint = (
        f"The requested region image would exceed the {BROWSER_MODEL_IMAGE_MAX_LONG_EDGE} px long edge "
        "that model images are bounded to. Lower scale, or clip a smaller box, so the image you are "
        "told about is the image you receive."
    )


def _region_dom_viewport(payload: dict[str, Any]) -> tuple[float, float]:
    coordinate_space = payload.get("coordinate_space")
    if not isinstance(coordinate_space, dict) or coordinate_space.get("unit") != "css_px":
        raise ValueError("Browser screenshot region requires measured CSS viewport coordinates")
    if _frame_coordinate_space_name(coordinate_space, source=str(payload.get("source") or "")) not in {
        "browser_css_viewport", "browser_cdp_viewport", "browser_dom_client_rect",
    }:
        raise ValueError("Browser screenshot region requires viewport, not document/image coordinates")
    # The visible browser can publish a virtual AI viewport different from DOM input space.
    profile = payload.get("viewport_profile")
    profile = profile if isinstance(profile, dict) else {}
    input_viewport = payload.get("inputViewport") or payload.get("input_viewport") or profile.get("input_viewport_css_px")
    if input_viewport is not None:
        if not isinstance(input_viewport, dict):
            raise ValueError("Browser screenshot DOM input viewport is invalid")
        width, height = input_viewport.get("width"), input_viewport.get("height")
    else:
        width = coordinate_space.get("viewport_width", coordinate_space.get("width"))
        height = coordinate_space.get("viewport_height", coordinate_space.get("height"))
    width = _region_finite_number(width, name="viewport width")
    height = _region_finite_number(height, name="viewport height")
    if width <= 0 or height <= 0:
        raise BrowserScreenshotRegionViewportUnavailableError(
            "Browser screenshot clip/scale needs this capture's DOM viewport size, which is reported as zero"
        )
    return width, height


class BrowserScreenshotElementNotVisibleError(BrowserScreenshotRegionError):
    """The element's box does not overlap the viewport this capture measured.

    Cropping to an empty or off-screen intersection would return pixels that are
    not the element, so the request fails instead of describing the wrong box.
    Only the element route reaches this, and it has already scrolled the page by
    the time the capture is measured, so the failure admits that.
    """

    error_code = "browser_target_not_visible"
    next_action = "scroll_the_element_into_view_then_retry"
    # Unreachable except from the element route, so it holds even when this is
    # raised straight out of intersect_element_clip_with_capture_viewport.
    side_effect_started = True
    hint = (
        "The element's box does not overlap this capture's viewport. Scroll it into view, "
        "or take the screenshot without ref/selector/target."
    )


def intersect_element_clip_with_capture_viewport(
    payload: dict[str, object],
    element_clip: dict[str, object],
) -> tuple[dict[str, float], bool]:
    """Clip an element rect to the DOM viewport THIS capture reports.

    The pointer path clamps a target against the display snapshot, which can
    disagree with the capture artifact's own viewport. Intersecting here, with
    the artifact in hand, is what makes the returned pixels actually the element.
    Returns the clip and whether the element extended past the viewport.
    """

    viewport_width, viewport_height = _region_dom_viewport(payload)
    left = _region_finite_number(element_clip.get("left", element_clip.get("x")), name="element left")
    top = _region_finite_number(element_clip.get("top", element_clip.get("y")), name="element top")
    width = _region_finite_number(element_clip.get("width"), name="element width")
    height = _region_finite_number(element_clip.get("height"), name="element height")
    x0, y0 = max(0.0, left), max(0.0, top)
    x1, y1 = min(viewport_width, left + width), min(viewport_height, top + height)
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise BrowserScreenshotElementNotVisibleError(
            f"Element box ({left:g},{top:g} {width:g}x{height:g}) does not overlap the "
            f"{viewport_width:g}x{viewport_height:g} CSS viewport of this capture"
        )
    clipped = (x0, y0, x1, y1) != (left, top, left + width, top + height)
    return {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}, clipped


# A canonical screenshot artifact as the runtimes hand it over: CDP-shaped keys
# whose values really are untyped at this boundary, named once instead of six times.
_ScreenshotArtifact = dict[str, Any]


def materialize_browser_screenshot_region(
    session_id: str,
    payload: _ScreenshotArtifact,
    clip: dict[str, Any] | None = None,
    scale: float = 1,
    element_clip: dict[str, object] | None = None,
) -> _ScreenshotArtifact:
    """Materialize a region and keep its refusals honest about the route taken.

    An element capture (``element_clip``) has already scrolled the element into
    view by the time these pixels are measured, so every refusal raised while
    serving one happens with the page moved - an off-screen box, an oversized
    region, an unmeasurable viewport alike. Marking them here, where the route
    is known, is why a later refusal added to the pixel path cannot quietly go
    back to claiming the page was untouched. A plain clip/scale request reads
    pixels and touches nothing, so it keeps ``side_effect_started: false``.
    """

    if element_clip is None:
        return _materialize_browser_screenshot_region_pixels(session_id, payload, clip, scale, None)
    try:
        return _materialize_browser_screenshot_region_pixels(session_id, payload, clip, scale, element_clip)
    except BrowserScreenshotRegionError as exc:
        exc.mark_element_route()
        raise


def _materialize_browser_screenshot_region_pixels(
    session_id: str,
    payload: _ScreenshotArtifact,
    clip: dict[str, Any] | None,
    scale: float,
    element_clip: dict[str, object] | None,
) -> _ScreenshotArtifact:
    """Crop a canonical screenshot in DOM viewport CSS px and resample its actual pixels.

    ``scale`` is desired image px per CSS px, not browser zoom or extra captured detail.
    No clip and unit scale is an identity/no-I/O operation. Other calls require an
    original same-session viewport artifact, finite in-bounds geometry, and at most
    32M decoded source/output pixels. Returned image coordinates require the explicit
    ``image_to_dom`` affine transform and the original observation's basis_frame_id.
    """
    requested_scale = _region_finite_number(scale, name="scale")
    if not .25 <= requested_scale <= 4:
        raise ValueError("Browser screenshot scale must be between 0.25 and 4")
    if clip is None and element_clip is None and requested_scale == 1:
        return payload
    if not isinstance(payload, dict):
        raise ValueError("Browser screenshot region requires a canonical artifact payload")
    element_clipped_to_viewport: bool | None = None
    if element_clip is not None:
        if clip is not None:
            raise ValueError("Browser screenshot clip and element capture cannot be combined")
        clip, element_clipped_to_viewport = intersect_element_clip_with_capture_viewport(payload, element_clip)
    source_path = _region_source_path(session_id, payload)
    viewport_width, viewport_height = _region_dom_viewport(payload)
    if clip is None:
        region = {"x": 0.0, "y": 0.0, "width": viewport_width, "height": viewport_height}
    else:
        if not isinstance(clip, dict) or set(clip) != {"x", "y", "width", "height"}:
            raise ValueError("Browser screenshot clip requires exactly x, y, width, height")
        region = {key: _region_finite_number(clip[key], name=f"clip.{key}") for key in ("x", "y", "width", "height")}
    x, y, width, height = (region[key] for key in ("x", "y", "width", "height"))
    if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > viewport_width or y + height > viewport_height:
        raise ValueError("Browser screenshot clip must be positive and within the DOM viewport")
    scaled_width, scaled_height = width * requested_scale, height * requested_scale
    if (
        not math.isfinite(scaled_width) or not math.isfinite(scaled_height)
        or max(scaled_width, scaled_height) > _BROWSER_REGION_MAX_PIXELS
    ):
        raise ValueError("Browser screenshot region exceeds the pixel limit")
    image_width = max(1, int(math.floor(scaled_width + .5)))
    image_height = max(1, int(math.floor(scaled_height + .5)))
    if image_width * image_height > _BROWSER_REGION_MAX_PIXELS:
        raise ValueError("Browser screenshot region exceeds the pixel limit")
    if max(image_width, image_height) > BROWSER_MODEL_IMAGE_MAX_LONG_EDGE:
        raise BrowserScreenshotRegionOversizedError(
            f"Browser screenshot region would be {image_width}x{image_height} px, longer than the "
            f"{BROWSER_MODEL_IMAGE_MAX_LONG_EDGE} px long edge a model image is bounded to"
        )

    from PIL import Image

    try:
        with Image.open(source_path) as image:
            source_width, source_height = image.size
            if source_width * source_height > _BROWSER_REGION_MAX_PIXELS:
                raise ValueError("Browser screenshot source exceeds the pixel limit")
            if (source_width, source_height) != (payload.get("width"), payload.get("height")):
                raise ValueError("Browser screenshot source dimensions disagree with its artifact")
            if image.mode not in {"RGB", "RGBA", "L", "LA"}:
                image = image.convert("RGBA")
            box = (
                x / viewport_width * source_width,
                y / viewport_height * source_height,
                (x + width) / viewport_width * source_width,
                (y + height) / viewport_height * source_height,
            )
            # resize(box=...) retains fractional CSS boundaries without integer crop drift.
            with image.resize((image_width, image_height), Image.Resampling.LANCZOS, box=box) as cropped:
                output = io.BytesIO()
                cropped.save(output, format="PNG")
                image_bytes = output.getvalue()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Browser screenshot source is not a usable bounded image") from exc

    source_coordinates = payload["coordinate_space"]
    coordinates = {
        key: _clone_json_like(source_coordinates[key])
        for key in ("current_url", "current_title", "page_width", "page_height", "scroll_x", "scroll_y", "device_scale_factor", "target_id")
        if key in source_coordinates
    }
    coordinates.update({
        "type": "viewport_region_coordinate_space", "coordinate_system": "dom_client",
        "unit": "css_px", "origin": "top_left",
        "width": viewport_width, "height": viewport_height,
        "viewport_width": viewport_width, "viewport_height": viewport_height,
        "image_width": image_width, "image_height": image_height,
        "screenshot_width": image_width, "screenshot_height": image_height,
        "region": _clone_json_like(region),
        "pixel_to_action_scale_x": width / image_width,
        "pixel_to_action_scale_y": height / image_height,
        "pixel_to_action_offset_x": x, "pixel_to_action_offset_y": y,
        "action_to_pixel_scale_x": image_width / width,
        "action_to_pixel_scale_y": image_height / height,
        "action_to_pixel_offset_x": -x * image_width / width,
        "action_to_pixel_offset_y": -y * image_height / height,
    })
    identity_mapping = (x == 0 and y == 0 and width == viewport_width and height == viewport_height
                        and image_width == viewport_width and image_height == viewport_height)
    coordinates["is_1_to_1"] = coordinates["image_is_1_to_1_with_ai_viewport"] = identity_mapping
    # Preserve identity/provenance, not unbounded raw aliases carrying stale 0-origin geometry.
    extra = {
        key: _clone_json_like(payload[key])
        for key in ("success", "source_identity", "capture_source", "viewport_id", "target_id", "surface_id", "slot_type", "runtime_owner", "runtime_mode", "session_id")
        if key in payload
    }
    result = materialize_browser_screenshot_bytes(
        session_id=session_id, image_bytes=image_bytes, mime_type="image/png",
        source=str(payload.get("source") or "browser"), url=payload.get("url"), title=payload.get("title"),
        extra=extra, coordinate_space=coordinates, resize_to_coordinate_space=False,
    )
    frame = result["viewport_frame"]
    frame_id, parent_frame_id = result["frame_id"], payload["frame_id"]
    image_to_dom = {
        "from_frame_id": frame_id, "to_frame_id": parent_frame_id,
        "from_coordinate_space": "image_pixel", "to_coordinate_space": "browser_dom_client_rect",
        "method": "crop_and_scale_to_dom_viewport", "confidence": "measured",
        "scale_x": width / image_width, "scale_y": height / image_height,
        "offset_x": x, "offset_y": y,
    }
    coordinates["basis_frame_id"] = parent_frame_id
    coordinates["image_to_dom"] = _clone_json_like(image_to_dom)
    frame.update({
        "basis_frame_id": parent_frame_id, "parent_frame_id": parent_frame_id,
        "coordinate_space": "image_pixel",
        "logical_size": {"width": image_width, "height": image_height, "unit": "px"},
        "transforms": [_clone_json_like(image_to_dom)],
    })
    dom_rect = {**region, "coordinate_space": "browser_dom_client_rect", "frame_id": parent_frame_id, "unit": "css_px"}
    for key in ("action_rect", "content_rect", "visible_rect"):
        frame[key] = _clone_json_like(dom_rect)
    sampling = {
        "method": "lanczos", "detail_added": False,
        "source_image_size": {"width": source_width, "height": source_height, "unit": "px"},
        "source_pixels_per_css_pixel_x": source_width / viewport_width,
        "source_pixels_per_css_pixel_y": source_height / viewport_height,
        "output_pixels_per_css_pixel_x": image_width / width,
        "output_pixels_per_css_pixel_y": image_height / height,
        "upsampled": image_width / width > source_width / viewport_width or image_height / height > source_height / viewport_height,
    }
    frame["source_detail"].update({
        "coordinate_space": _clone_json_like(coordinates),
        "source_artifact_path": str(source_path), "region": _clone_json_like(region),
        "sampling": _clone_json_like(sampling),
    })
    result.update({
        "basis_frame_id": parent_frame_id, "coordinate_space": coordinates,
        "image_to_dom": image_to_dom, "region": region, "scale": requested_scale,
        "sampling": sampling, "original_screenshot": _overview_artifact_projection(payload),
    })
    if element_clipped_to_viewport is not None:
        result["element"] = {
            "box": {key: float(element_clip[key]) for key in ("left", "top", "width", "height") if key in element_clip},
            "captured_region": _clone_json_like(region),
            "clipped_to_viewport": element_clipped_to_viewport,
        }
    for segment in (*result["content"], *result["output_segments"]):
        segment["coordinate_space"] = _clone_json_like(coordinates)
        segment["image_to_dom"] = _clone_json_like(image_to_dom)
        segment["region"] = _clone_json_like(region)
        segment["scale"] = requested_scale
        segment["sampling"] = _clone_json_like(sampling)
        _attach_viewport_frame_to_segment(segment, frame)
    return result


def materialize_browser_screenshot_base64(
    *,
    session_id: str,
    screenshot_b64: str,
    mime_type: str = "image/png",
    source: str,
    url: str | None = None,
    title: str | None = None,
    extra: dict[str, Any] | None = None,
    coordinate_space: dict[str, Any] | None = None,
    resize_to_coordinate_space: bool = True,
) -> dict[str, Any]:
    try:
        image_bytes = base64.b64decode(screenshot_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Browser screenshot payload was not valid base64") from exc
    return materialize_browser_screenshot_bytes(
        session_id=session_id,
        image_bytes=image_bytes,
        mime_type=mime_type,
        source=source,
        url=url,
        title=title,
        extra=extra,
        coordinate_space=coordinate_space,
        resize_to_coordinate_space=resize_to_coordinate_space,
    )


_BROWSER_OVERVIEW_DEFAULT_TILE_HEIGHT = 1200
_BROWSER_OVERVIEW_DEFAULT_MAX_TILES = 24
_BROWSER_OVERVIEW_DEFAULT_MAX_HEIGHT = 30000
_BROWSER_OVERVIEW_CONTACT_CELL_WIDTH = 560
_BROWSER_OVERVIEW_CONTACT_CELL_MAX_HEIGHT = 900
_BROWSER_OVERVIEW_CONTACT_LABEL_HEIGHT = 36
_BROWSER_OVERVIEW_CONTACT_PADDING = 12


def _bounded_positive_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    resolved = _positive_int(value) or int(default)
    return min(max(int(resolved), int(minimum)), int(maximum))


def _overview_columns(tile_count: int, requested: Any = None) -> int:
    if requested not in (None, "", "auto"):
        return _bounded_positive_int(requested, default=1, minimum=1, maximum=4)
    if tile_count <= 4:
        return 1
    if tile_count <= 10:
        return 2
    return 3


def _overview_artifact_projection(artifact: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "path",
        "saved",
        "file_uri",
        "files_url",
        "mime_type",
        "media_type",
        "size",
        "size_bytes",
        "source",
        "width",
        "height",
        "frame_id",
        "basis_frame_id",
        "coordinate_space",
        "viewport_frame",
        "output_segments",
        "url",
        "title",
    )
    return {key: _clone_json_like(artifact[key]) for key in keys if artifact.get(key) is not None}


def _browser_overview_document_dimensions(
    *,
    image_width: int,
    image_height: int,
    page_width: Any,
    page_height: Any,
    coordinate_space: dict[str, Any] | None,
) -> tuple[int, int]:
    payload = coordinate_space or {}
    resolved_width = (
        _positive_int(page_width)
        or _positive_int(payload.get("page_width"))
        or _positive_int(payload.get("document_width"))
        or _positive_int(payload.get("viewport_width"))
        or _positive_int(payload.get("width"))
        or int(image_width)
    )
    resolved_height = (
        _positive_int(page_height)
        or _positive_int(payload.get("page_height"))
        or _positive_int(payload.get("document_height"))
        or int(image_height)
    )
    return max(int(resolved_width), 1), max(int(resolved_height), 1)


def _browser_overview_document_coordinate_space(
    *,
    document_width: int,
    document_height: int,
    coordinate_space: dict[str, Any] | None,
) -> dict[str, Any]:
    payload = dict(coordinate_space or {})
    payload.update(
        {
            "coordinate_system": "document_css_px",
            "unit": "css_px",
            "origin": "top_left",
            "width": int(document_width),
            "height": int(document_height),
            "viewport_width": int(document_width),
            "viewport_height": int(document_height),
            "page_width": int(document_width),
            "page_height": int(document_height),
            "overview_only": True,
            "mutation_coordinates_supported": False,
        }
    )
    return payload


def _browser_overview_tile_bytes(
    image_bytes: bytes,
    *,
    image_rect: dict[str, int],
    mime_type: str,
) -> bytes:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            crop = image.crop(
                (
                    int(image_rect["x"]),
                    int(image_rect["y"]),
                    int(image_rect["x"] + image_rect["width"]),
                    int(image_rect["y"] + image_rect["height"]),
                )
            )
            output = io.BytesIO()
            fmt = "JPEG" if mime_type == "image/jpeg" else "WEBP" if mime_type == "image/webp" else "PNG"
            crop.save(output, format=fmt)
            return output.getvalue()
    except Exception as exc:
        raise ValueError("Browser overview source image could not be tiled") from exc


def _build_browser_overview_contact_sheet(
    tile_bytes: list[bytes],
    *,
    tile_rects: list[dict[str, int]],
    columns: int,
) -> bytes:
    try:
        from PIL import Image, ImageDraw, ImageFont

        thumbnails: list[Image.Image] = []
        for raw in tile_bytes:
            with Image.open(io.BytesIO(raw)) as image:
                converted = image.convert("RGB")
                scale = min(
                    float(_BROWSER_OVERVIEW_CONTACT_CELL_WIDTH) / float(max(converted.width, 1)),
                    float(_BROWSER_OVERVIEW_CONTACT_CELL_MAX_HEIGHT) / float(max(converted.height, 1)),
                )
                target = (
                    max(1, int(round(converted.width * scale))),
                    max(1, int(round(converted.height * scale))),
                )
                thumbnails.append(converted.resize(target, Image.Resampling.LANCZOS))

        resolved_columns = max(int(columns), 1)
        cell_width = _BROWSER_OVERVIEW_CONTACT_CELL_WIDTH + (_BROWSER_OVERVIEW_CONTACT_PADDING * 2)
        rows = max(1, int(math.ceil(len(thumbnails) / float(resolved_columns))))
        row_thumbnail_heights = [
            max(
                (thumbnail.height for thumbnail in thumbnails[row * resolved_columns : (row + 1) * resolved_columns]),
                default=1,
            )
            for row in range(rows)
        ]
        row_heights = [
            height + _BROWSER_OVERVIEW_CONTACT_LABEL_HEIGHT + (_BROWSER_OVERVIEW_CONTACT_PADDING * 2)
            for height in row_thumbnail_heights
        ]
        row_offsets: list[int] = []
        running_offset = 0
        for row_height in row_heights:
            row_offsets.append(running_offset)
            running_offset += row_height

        sheet = Image.new(
            "RGB",
            (cell_width * resolved_columns, max(running_offset, 1)),
            color=(245, 247, 250),
        )
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default()
        for index, thumbnail in enumerate(thumbnails):
            row = index // resolved_columns
            column = index % resolved_columns
            cell_x = column * cell_width
            cell_y = row_offsets[row]
            cell_height = row_heights[row]
            image_x = cell_x + _BROWSER_OVERVIEW_CONTACT_PADDING + max(
                0, (_BROWSER_OVERVIEW_CONTACT_CELL_WIDTH - thumbnail.width) // 2
            )
            image_y = (
                cell_y
                + _BROWSER_OVERVIEW_CONTACT_LABEL_HEIGHT
                + _BROWSER_OVERVIEW_CONTACT_PADDING
                + max(0, (row_thumbnail_heights[row] - thumbnail.height) // 2)
            )
            draw.rounded_rectangle(
                (
                    cell_x + 4,
                    cell_y + 4,
                    cell_x + cell_width - 4,
                    cell_y + cell_height - 4,
                ),
                radius=12,
                fill=(255, 255, 255),
                outline=(210, 216, 224),
                width=2,
            )
            rect = tile_rects[index]
            label = f"{index + 1}  y={rect['y']}–{rect['y'] + rect['height']}"
            draw.text(
                (cell_x + _BROWSER_OVERVIEW_CONTACT_PADDING, cell_y + 12),
                label,
                fill=(28, 35, 45),
                font=font,
            )
            sheet.paste(thumbnail, (image_x, image_y))

        output = io.BytesIO()
        sheet.save(output, format="PNG", optimize=True)
        return output.getvalue()
    except Exception as exc:
        raise ValueError("Browser overview contact sheet could not be composed") from exc


def _browser_overview_tile_quality(tile_bytes: bytes) -> dict[str, Any]:
    """Return bounded pixel evidence without treating white pages as failures by itself."""

    try:
        from PIL import Image, ImageStat

        with Image.open(io.BytesIO(tile_bytes)) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((96, 96), Image.Resampling.BILINEAR)
            grayscale = rgb.convert("L")
            pixels = list(rgb.getdata())
            luminance = list(grayscale.getdata())
            pixel_count = max(len(pixels), 1)
            near_white_ratio = sum(1 for red, green, blue in pixels if red >= 245 and green >= 245 and blue >= 245) / pixel_count
            quantized: dict[tuple[int, int, int], int] = {}
            for red, green, blue in pixels:
                key = (red // 16, green // 16, blue // 16)
                quantized[key] = quantized.get(key, 0) + 1
            dominant_color_ratio = max(quantized.values(), default=0) / pixel_count
            edge_changes = 0
            edge_comparisons = 0
            width, height = grayscale.size
            for y in range(height):
                row_offset = y * width
                for x in range(width):
                    value = luminance[row_offset + x]
                    if x + 1 < width:
                        edge_comparisons += 1
                        edge_changes += int(abs(value - luminance[row_offset + x + 1]) >= 18)
                    if y + 1 < height:
                        edge_comparisons += 1
                        edge_changes += int(abs(value - luminance[row_offset + width + x]) >= 18)
            edge_ratio = edge_changes / max(edge_comparisons, 1)
            luminance_stddev = float(ImageStat.Stat(grayscale).stddev[0])
            low_information = bool(
                (near_white_ratio >= 0.998 and edge_ratio <= 0.006)
                or (dominant_color_ratio >= 0.985 and luminance_stddev <= 5.0 and edge_ratio <= 0.012)
            )
            digest_source = grayscale.resize((24, 24), Image.Resampling.BILINEAR).tobytes()
            return {
                "near_white_ratio": round(near_white_ratio, 6),
                "dominant_color_ratio": round(dominant_color_ratio, 6),
                "luminance_stddev": round(luminance_stddev, 4),
                "edge_ratio": round(edge_ratio, 6),
                "low_information": low_information,
                "digest": hashlib.sha256(digest_source).hexdigest()[:16],
                "sample_width": int(width),
                "sample_height": int(height),
            }
    except Exception as exc:
        return {"assessed": False, "error": str(exc), "low_information": False}


def _browser_overview_render_quality(
    *,
    tile_images: list[bytes],
    tile_rects: list[dict[str, int]],
    geometry_complete: bool,
    extra: dict[str, Any] | None,
) -> dict[str, Any]:
    quality_tiles = [_browser_overview_tile_quality(tile_image) for tile_image in tile_images]
    stabilization = dict((extra or {}).get("stabilization") or {})
    capture = dict((extra or {}).get("capture") or {})
    expected_ranges = [
        dict(item)
        for item in stabilization.get("expected_content_ranges", [])
        if isinstance(item, dict)
    ]
    low_information_indices = [
        index + 1
        for index, quality in enumerate(quality_tiles)
        if bool(quality.get("low_information"))
    ]
    expected_low_information_indices: list[int] = []
    for index, rect in enumerate(tile_rects):
        tile_start = int(rect.get("y") or 0)
        tile_end = tile_start + int(rect.get("height") or 0)
        expected = any(
            int(item.get("y") or 0) < tile_end
            and int(item.get("y") or 0) + max(int(item.get("viewport_height") or 0), 1) > tile_start
            and (
                int(item.get("visible_text_chars") or 0) >= 40
                or int(item.get("visible_images") or 0) > 0
                or int(item.get("visible_elements") or 0) >= 8
            )
            for item in expected_ranges
        )
        if expected and index + 1 in low_information_indices:
            expected_low_information_indices.append(index + 1)

    duplicate_adjacent_pairs: list[list[int]] = []
    for index in range(1, len(quality_tiles)):
        previous = quality_tiles[index - 1]
        current = quality_tiles[index]
        if previous.get("digest") and previous.get("digest") == current.get("digest"):
            duplicate_adjacent_pairs.append([index, index + 1])

    assessed = bool(stabilization.get("performed") or expected_ranges)
    capture_method = coerce_optional_text(capture.get("method"))
    stitched_capture = capture_method == "cdp_viewport_scroll_stitch"
    reasons: list[str] = []
    if int(stabilization.get("nested_scroll_container_count") or 0) > 0:
        reasons.append("nested_scroll_content_not_expanded")
    if assessed and stabilization.get("height_stable") is False:
        reasons.append("document_height_not_stable")
    if assessed and int(stabilization.get("pending_images") or 0) > 0:
        reasons.append("pending_images_after_stabilization")
    if bool(stabilization.get("virtualization_suspected")) and not stitched_capture:
        reasons.append("virtualization_suspected_atomic_capture")
    if expected_low_information_indices:
        reasons.append("expected_content_tile_low_information")
    if bool(stabilization.get("virtualization_suspected")) and duplicate_adjacent_pairs and not stitched_capture:
        reasons.append("virtualization_suspected_duplicate_tiles")
    if capture.get("complete") is False:
        reasons.append("capture_reported_partial")

    if reasons:
        status = "suspected_incomplete"
        render_complete: bool | None = False
    elif assessed and geometry_complete:
        status = "complete"
        render_complete = True
    else:
        status = "unassessed"
        render_complete = None

    return {
        "status": status,
        "assessed": assessed,
        "complete": render_complete,
        "partial": bool(reasons),
        "reasons": reasons,
        "capture_method": capture_method,
        "virtualization_suspected": bool(stabilization.get("virtualization_suspected")),
        "low_information_tile_indices": low_information_indices,
        "expected_content_low_information_tile_indices": expected_low_information_indices,
        "duplicate_adjacent_tile_pairs": duplicate_adjacent_pairs,
        "tiles": [
            {"index": index + 1, **quality}
            for index, quality in enumerate(quality_tiles)
        ],
    }


def materialize_browser_page_overview_bytes(
    *,
    session_id: str,
    image_bytes: bytes,
    source: str,
    mime_type: str = "image/png",
    url: str | None = None,
    title: str | None = None,
    page_width: int | None = None,
    page_height: int | None = None,
    coordinate_space: dict[str, Any] | None = None,
    columns: int | str | None = None,
    tile_height: int = _BROWSER_OVERVIEW_DEFAULT_TILE_HEIGHT,
    max_tiles: int = _BROWSER_OVERVIEW_DEFAULT_MAX_TILES,
    max_height: int = _BROWSER_OVERVIEW_DEFAULT_MAX_HEIGHT,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Materialize a bounded page atlas from one runtime-owned full-page image.

    Overview coordinates are document-map metadata only. They are deliberately not
    promoted as direct mutation coordinates; callers must take a fresh browser
    snapshot/frame before interacting with the page.
    """

    dimensions = _image_dimensions(image_bytes)
    if dimensions is None:
        raise ValueError("Browser overview source image dimensions are unavailable")
    image_width, image_height = dimensions
    document_width, document_height = _browser_overview_document_dimensions(
        image_width=image_width,
        image_height=image_height,
        page_width=page_width,
        page_height=page_height,
        coordinate_space=coordinate_space,
    )
    resolved_tile_height = _bounded_positive_int(
        tile_height,
        default=_BROWSER_OVERVIEW_DEFAULT_TILE_HEIGHT,
        minimum=256,
        maximum=4000,
    )
    resolved_max_tiles = _bounded_positive_int(
        max_tiles,
        default=_BROWSER_OVERVIEW_DEFAULT_MAX_TILES,
        minimum=1,
        maximum=50,
    )
    resolved_max_height = _bounded_positive_int(
        max_height,
        default=_BROWSER_OVERVIEW_DEFAULT_MAX_HEIGHT,
        minimum=256,
        maximum=100000,
    )
    overview_extra = dict(extra or {})
    capture_extra = dict(overview_extra.get("capture") or {})
    source_document_height = min(
        document_height,
        _positive_int(capture_extra.get("document_height")) or document_height,
    )
    # Pixel geometry is evidence, declared document metrics are not. A legacy
    # Desktop may return viewport pixels to an overview command. Never stretch
    # that image over a fictitious full document or mint fake tile rectangles.
    pixel_scale = float(image_width) / float(max(document_width, 1))
    measured_source_height = max(1, int(round(image_height / max(pixel_scale, 1e-9))))
    source_geometry_mismatch = abs(measured_source_height - source_document_height) > max(2, source_document_height * .15)
    if source_geometry_mismatch:
        source_document_height = min(source_document_height, measured_source_height)
    bounded_document_height = min(document_height, source_document_height, resolved_max_height)
    requested_tile_count = max(1, int(math.ceil(min(document_height, resolved_max_height) / float(resolved_tile_height))))
    available_tile_count = max(1, int(math.ceil(bounded_document_height / float(resolved_tile_height))))
    tile_count = min(available_tile_count, resolved_max_tiles)
    captured_document_height = min(
        document_height,
        source_document_height,
        resolved_max_height,
        tile_count * resolved_tile_height,
    )
    resolved_columns = _overview_columns(tile_count, columns)
    document_coordinate_space = _browser_overview_document_coordinate_space(
        document_width=document_width,
        document_height=document_height,
        coordinate_space=coordinate_space,
    )
    overview_extra.update(
        {
            "overview_role": "full_page",
            "overview_only": True,
            "mutation_coordinates_supported": False,
        }
    )
    full_page_artifact = materialize_browser_screenshot_bytes(
        session_id=session_id,
        image_bytes=image_bytes,
        mime_type=mime_type,
        source=source,
        url=url,
        title=title,
        extra=overview_extra,
        coordinate_space=document_coordinate_space,
        resize_to_coordinate_space=False,
    )

    scale_x = float(image_width) / float(document_width)
    scale_y = float(image_height) / float(max(source_document_height, 1))
    tile_payloads: list[dict[str, Any]] = []
    tile_images: list[bytes] = []
    tile_rects: list[dict[str, int]] = []
    for index in range(tile_count):
        document_y = index * resolved_tile_height
        document_tile_height = min(resolved_tile_height, captured_document_height - document_y)
        if document_tile_height <= 0:
            break
        document_rect = {
            "x": 0,
            "y": int(document_y),
            "width": int(document_width),
            "height": int(document_tile_height),
            "coordinate_space": "document_css_px",
            "unit": "css_px",
        }
        pixel_y = min(image_height - 1, max(0, int(round(document_y * scale_y))))
        pixel_end = min(image_height, max(pixel_y + 1, int(round((document_y + document_tile_height) * scale_y))))
        image_rect = {
            "x": 0,
            "y": int(pixel_y),
            "width": int(image_width),
            "height": int(pixel_end - pixel_y),
        }
        tile_image = _browser_overview_tile_bytes(
            image_bytes,
            image_rect=image_rect,
            mime_type=mime_type,
        )
        tile_images.append(tile_image)
        tile_rects.append(document_rect)
        tile_coordinate_space = _browser_overview_document_coordinate_space(
            document_width=document_width,
            document_height=document_tile_height,
            coordinate_space={
                **document_coordinate_space,
                "document_offset_x": 0,
                "document_offset_y": int(document_y),
                "page_width": int(document_width),
                "page_height": int(document_height),
            },
        )
        tile_artifact = materialize_browser_screenshot_bytes(
            session_id=session_id,
            image_bytes=tile_image,
            mime_type=mime_type,
            source=f"{source}_overview_tile",
            url=url,
            title=title,
            extra={
                **dict(extra or {}),
                "overview_role": "tile",
                "overview_only": True,
                "mutation_coordinates_supported": False,
                "tile_index": index + 1,
                "document_rect": document_rect,
                "image_rect": image_rect,
            },
            coordinate_space=tile_coordinate_space,
            resize_to_coordinate_space=False,
        )
        tile_payloads.append(
            {
                "index": index + 1,
                "row": index // resolved_columns,
                "column": index % resolved_columns,
                "document_rect": document_rect,
                "image_rect": image_rect,
                "artifact": _overview_artifact_projection(tile_artifact),
            }
        )

    contact_sheet_bytes = _build_browser_overview_contact_sheet(
        tile_images,
        tile_rects=tile_rects,
        columns=resolved_columns,
    )
    contact_sheet_artifact = materialize_browser_screenshot_bytes(
        session_id=session_id,
        image_bytes=contact_sheet_bytes,
        mime_type="image/png",
        source=f"{source}_overview_contact_sheet",
        url=url,
        title=title,
        extra={
            **dict(extra or {}),
            "overview_role": "contact_sheet",
            "overview_only": True,
            "mutation_coordinates_supported": False,
            "columns": resolved_columns,
            "tile_count": len(tile_payloads),
        },
        coordinate_space=None,
        resize_to_coordinate_space=False,
    )

    warnings: list[str] = []
    if document_height > resolved_max_height:
        warnings.append("document_height_exceeded_max_height")
    if requested_tile_count > resolved_max_tiles:
        warnings.append("tile_count_exceeded_max_tiles")
    expected_image_height = float(source_document_height) * scale_x
    if source_geometry_mismatch or (expected_image_height > 0 and abs(float(image_height) - expected_image_height) / expected_image_height > 0.15):
        warnings.append("source_image_aspect_differs_from_document_metrics")
    geometry_complete = captured_document_height >= document_height and not {
        "document_height_exceeded_max_height",
        "tile_count_exceeded_max_tiles",
        "source_image_aspect_differs_from_document_metrics",
    }.intersection(warnings)
    coverage_ratio = min(1.0, float(captured_document_height) / float(max(document_height, 1)))
    render_quality = _browser_overview_render_quality(
        tile_images=tile_images,
        tile_rects=tile_rects,
        geometry_complete=bool(geometry_complete),
        extra=extra,
    )
    if source_geometry_mismatch:
        render_quality["status"] = "suspected_incomplete"
        render_quality["complete"] = False
        render_quality["partial"] = True
        render_quality["reasons"].append("source_image_geometry_unverified")
    if render_quality["status"] == "suspected_incomplete":
        warnings.append("render_completeness_not_proven")
    partial = bool(not geometry_complete or render_quality.get("complete") is False)
    contact_projection = _overview_artifact_projection(contact_sheet_artifact)
    view = overview_extra.get("view", "contact_sheet")
    if view not in {"full_page", "contact_sheet"}:
        raise ValueError("overview view must be full_page or contact_sheet")
    selected_artifact = full_page_artifact if view == "full_page" else contact_sheet_artifact
    return {
        "view": view,
        "schema_version": "browser_page_overview.v1",
        "source": source,
        "url": url,
        "title": title,
        "overview_only": True,
        "mutation_coordinates_supported": False,
        "interaction_guidance": "Use a fresh browser snapshot/frame before mutation; overview document coordinates are orientation metadata only.",
        "document": {
            "width": int(document_width),
            "height": int(document_height),
            "unit": "css_px",
            "coordinate_space": "document_css_px",
        },
        "source_image": {
            "width": int(image_width),
            "height": int(image_height),
            "unit": "px",
            "scale_x": scale_x,
            "scale_y": scale_y,
            "document_height_covered": int(source_document_height),
        },
        "layout": {
            "columns": resolved_columns,
            "rows": int(math.ceil(len(tile_payloads) / float(resolved_columns))),
            "tile_height": resolved_tile_height,
            "tile_count": len(tile_payloads),
        },
        "limits": {
            "max_tiles": resolved_max_tiles,
            "max_height": resolved_max_height,
        },
        "coverage": {
            "requested_document_height": int(document_height),
            "captured_document_height": int(captured_document_height),
            "ratio": coverage_ratio,
            "complete": bool(geometry_complete),
            "meaning": "geometry_only",
            "geometry_ratio": coverage_ratio,
            "geometry_complete": bool(geometry_complete),
            "render_status": render_quality["status"],
            "render_complete": render_quality.get("complete"),
        },
        "geometry_coverage": {
            "requested_document_height": int(document_height),
            "captured_document_height": int(captured_document_height),
            "ratio": coverage_ratio,
            "complete": bool(geometry_complete),
        },
        "render_quality": render_quality,
        "partial": partial,
        "warnings": warnings,
        "contact_sheet": contact_projection,
        "full_page": _overview_artifact_projection(full_page_artifact),
        "tiles": tile_payloads,
        "content": _clone_json_like(selected_artifact.get("content") or []),
        "output_segments": _clone_json_like(selected_artifact.get("output_segments") or []),
    }


def materialize_browser_page_overview_base64(
    *,
    session_id: str,
    screenshot_b64: str,
    source: str,
    mime_type: str = "image/png",
    **kwargs: Any,
) -> dict[str, Any]:
    try:
        image_bytes = base64.b64decode(screenshot_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Browser overview screenshot payload was not valid base64") from exc
    return materialize_browser_page_overview_bytes(
        session_id=session_id,
        image_bytes=image_bytes,
        source=source,
        mime_type=mime_type,
        **kwargs,
    )


__all__ = [
    "_files_root",
    "_screenshot_root",
    "_session_screenshot_dir",
    "_safe_session_id",
    "materialize_browser_page_overview_base64",
    "materialize_browser_page_overview_bytes",
    "materialize_browser_screenshot_base64",
    "materialize_browser_screenshot_bytes",
]
