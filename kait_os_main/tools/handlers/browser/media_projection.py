"""Model-facing browser media projection (F6a′).

Two facts reach the model after a capture: the image itself, and how to turn a
pixel in that image back into a coordinate the browser accepts. Everything else
in a raw screenshot artifact - local absolute paths, ``file://`` URIs, the full
``viewport_frame`` provenance record - is storage/UI ownership and is dropped
here, at the model boundary, instead of being re-derived by every caller.

The coordinate fact reuses Computer Use's ``coordinate_frame`` naming
(``origin_x``/``origin_y``/``scale_x``/``scale_y``/``width``/``height`` plus
``basis_frame_id``) so KAIT has one affine-frame vocabulary rather than two, and
adds ``coordinate_space`` because a browser click has to name the space it is
in. The mapping is always::

    action_x = origin_x + image_x * scale_x
    action_y = origin_y + image_y * scale_y
"""

from __future__ import annotations

_MODEL_IMAGE_PART_KEYS = ("type", "mime_type", "width", "height", "basis_frame_id")
_MODEL_IMAGE_URL_KEYS = ("url", "detail")
_ELEMENT_BOX_KEYS = ("left", "top", "width", "height")
_ELEMENT_REGION_KEYS = ("x", "y", "width", "height")

# Public click spaces (browser.json ``coordinate_space`` enum).
_DOM_CLIENT = "dom_client"
_AI_VIEWPORT = "ai_browser_viewport_css_px"
_VIEWPORT_SYSTEMS = {
    "viewport_css_px",
    "browser_css_viewport",
    "browser_cdp_viewport",
    "ai_browser_viewport_css_px",
}
_DOM_SYSTEMS = {"dom_client", "browser_dom_client_rect", "viewport_region_coordinate_space"}


def minimal_model_image_part(part: object) -> dict[str, object]:
    """Keep only what the model can act on: the image and its coordinate basis.

    Absolute artifact paths, ``file://`` URIs and the full viewport frame record
    are deliberately not copied; a model that receives them cannot use them and
    a transcript that stores them leaks the host filesystem layout.
    """

    if not isinstance(part, dict):
        return part  # type: ignore[return-value]
    minimal: dict[str, object] = {key: part[key] for key in _MODEL_IMAGE_PART_KEYS if key in part}
    image_url = part.get("image_url")
    if isinstance(image_url, dict):
        minimal["image_url"] = {key: image_url[key] for key in _MODEL_IMAGE_URL_KEYS if key in image_url}
    elif image_url is not None:
        minimal["image_url"] = image_url
    return minimal


def minimal_model_image_parts(parts: object) -> list[dict[str, object]]:
    if not isinstance(parts, list):
        return []
    return [minimal_model_image_part(part) for part in parts]


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    resolved = float(value)
    return resolved if resolved == resolved and abs(resolved) != float("inf") else None


def _positive_int(value: object) -> int | None:
    number = _finite(value)
    if number is None or number <= 0:
        return None
    return int(number)


def _public_coordinate_space(coordinate_space: dict[str, object], image_to_dom: object) -> str | None:
    if isinstance(image_to_dom, dict):
        target = str(image_to_dom.get("to_coordinate_space") or "").strip().lower()
        if target in _DOM_SYSTEMS:
            return _DOM_CLIENT
        if target in _VIEWPORT_SYSTEMS:
            return _AI_VIEWPORT
    for key in ("coordinate_space", "coordinate_system", "type"):
        raw = str(coordinate_space.get(key) or "").strip().lower()
        if raw in _DOM_SYSTEMS:
            return _DOM_CLIENT
        if raw in _VIEWPORT_SYSTEMS:
            return _AI_VIEWPORT
    return None


def browser_coordinate_frame(value: object) -> dict[str, object] | None:
    """Build the affine image -> click-coordinate frame for a capture artifact.

    Returns ``None`` when the capture does not report a measured mapping; an
    invented frame would be worse than no frame, because the model would click
    on it.
    """

    if not isinstance(value, dict):
        return None
    coordinate_space = value.get("coordinate_space")
    if not isinstance(coordinate_space, dict):
        return None
    width = _positive_int(coordinate_space.get("image_width")) or _positive_int(value.get("width"))
    height = _positive_int(coordinate_space.get("image_height")) or _positive_int(value.get("height"))
    if width is None or height is None:
        return None
    scale_x = _finite(coordinate_space.get("pixel_to_action_scale_x"))
    scale_y = _finite(coordinate_space.get("pixel_to_action_scale_y"))
    if scale_x is None or scale_y is None or scale_x <= 0 or scale_y <= 0:
        return None
    image_to_dom = coordinate_space.get("image_to_dom") or value.get("image_to_dom")
    space = _public_coordinate_space(coordinate_space, image_to_dom)
    if space is None:
        return None
    basis_frame_id = coordinate_space.get("basis_frame_id") or value.get("basis_frame_id")
    if not isinstance(basis_frame_id, str) or not basis_frame_id.strip():
        return None
    return {
        "origin_x": _finite(coordinate_space.get("pixel_to_action_offset_x")) or 0.0,
        "origin_y": _finite(coordinate_space.get("pixel_to_action_offset_y")) or 0.0,
        "scale_x": scale_x,
        "scale_y": scale_y,
        "width": width,
        "height": height,
        "basis_frame_id": basis_frame_id.strip(),
        "coordinate_space": space,
    }


def _projected_box(value: object, keys: tuple[str, ...]) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    projected: dict[str, float] = {}
    for key in keys:
        number = _finite(value.get(key))
        if number is None:
            return None
        projected[key] = number
    return projected


def browser_element_capture(value: object) -> dict[str, object] | None:
    """What an element-aimed capture actually contains.

    An element taller or wider than the viewport is captured as the part the
    viewport shows. Handing back only the cropped picture would let the model
    treat a slice as the whole control, so the element's own box and whether it
    was cut travel with the image; the captured region is added only when it
    differs from that box, so an element that fits costs nothing extra.
    """

    if not isinstance(value, dict):
        return None
    element = value.get("element")
    if not isinstance(element, dict):
        return None
    clipped = element.get("clipped_to_viewport")
    box = _projected_box(element.get("box"), _ELEMENT_BOX_KEYS)
    if not isinstance(clipped, bool) or box is None:
        return None
    fact: dict[str, object] = {"box": box, "clipped_to_viewport": clipped}
    if clipped:
        captured = _projected_box(element.get("captured_region"), _ELEMENT_REGION_KEYS)
        if captured is not None:
            fact["captured"] = captured
    return fact


def collect_browser_element_capture(value: object) -> dict[str, object] | None:
    """Find the element capture fact of the artifact a browser result carries."""

    if not isinstance(value, dict):
        return None
    fact = browser_element_capture(value)
    if fact is not None:
        return fact
    for key in ("payload", "screenshot"):
        nested = value.get(key)
        if isinstance(nested, dict):
            nested_fact = collect_browser_element_capture(nested)
            if nested_fact is not None:
                return nested_fact
    return None


def collect_browser_coordinate_frame(value: object) -> dict[str, object] | None:
    """Find the coordinate frame of the artifact a browser result carries."""

    if not isinstance(value, dict):
        return None
    frame = browser_coordinate_frame(value)
    if frame is not None:
        return frame
    for key in ("payload", "screenshot"):
        nested = value.get(key)
        if isinstance(nested, dict):
            nested_frame = collect_browser_coordinate_frame(nested)
            if nested_frame is not None:
                return nested_frame
    content = value.get("content")
    if isinstance(content, list):
        for part in content:
            part_frame = browser_coordinate_frame(part)
            if part_frame is not None:
                return part_frame
    return None


__all__ = [
    "browser_coordinate_frame",
    "browser_element_capture",
    "collect_browser_coordinate_frame",
    "collect_browser_element_capture",
    "minimal_model_image_part",
    "minimal_model_image_parts",
]
