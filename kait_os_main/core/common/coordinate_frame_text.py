"""One sentence that says how an image pixel becomes a coordinate to act on.

This lives beside the tool-result normalizer, not in the browser handler: the
normalizer must not import browser modules, and every producer of an affine
``coordinate_frame`` (browser today, Computer Use's own projection tomorrow)
should describe it the same way.
"""

from __future__ import annotations

REPEATED_FRAME_HEADLINE = (
    "Browser screenshot captured, but it repeated the previous frame pixel for pixel "
    "and may be stale. Confirm page state before concluding work is still in progress."
)


def _frame_number(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or abs(number) == float("inf"):
        return None
    return str(int(number)) if number == int(number) else f"{number:g}"


def _pixel_factor(scale: float) -> str:
    if scale == 1:
        return ""
    inverse = 1 / scale
    if abs(inverse - round(inverse)) < 1e-9 and round(inverse) > 1:
        return f"/{round(inverse)}"
    return f"*{scale:g}"


def coordinate_frame_sentence(frame: object) -> str | None:
    """Describe ``action = origin + image * scale`` in words, or say nothing.

    Returns ``None`` when the frame is incomplete, because a half-described
    mapping is worse than no mapping: the reader would still click on it.
    """

    if not isinstance(frame, dict):
        return None
    width = _frame_number(frame.get("width"))
    height = _frame_number(frame.get("height"))
    scale_x = frame.get("scale_x")
    scale_y = frame.get("scale_y")
    space = str(frame.get("coordinate_space") or "").strip()
    basis = str(frame.get("basis_frame_id") or "").strip()
    if width is None or height is None or not space or not basis:
        return None
    if isinstance(scale_x, bool) or isinstance(scale_y, bool):
        return None
    if not isinstance(scale_x, (int, float)) or not isinstance(scale_y, (int, float)):
        return None
    if scale_x <= 0 or scale_y <= 0:
        return None
    origin_x = _frame_number(frame.get("origin_x")) or "0"
    origin_y = _frame_number(frame.get("origin_y")) or "0"
    if origin_x == "0" and origin_y == "0" and scale_x == 1 and scale_y == 1:
        return (
            f"Image {width}x{height} px maps 1:1 to viewport coordinates; "
            f"use coordinate_space={space} (basis_frame_id={basis})."
        )
    return (
        f"Image {width}x{height} px; "
        f"viewport x = {origin_x} + image_x{_pixel_factor(float(scale_x))}, "
        f"y = {origin_y} + image_y{_pixel_factor(float(scale_y))} "
        f"in coordinate_space={space} (basis_frame_id={basis})."
    )


def browser_screenshot_sidecar_text(summary: object, frame: object, *, repeated: bool = False) -> str:
    """The screenshot headline plus, when it is known, the mapping to act on.

    ``repeated`` exists because the headline cannot be trusted to arrive. Measured
    2026-12-07: ``response_compaction._compact_screenshot_response`` drops ``summary``
    whenever the response carries ``output_segments`` (the image owns the visible
    output), so a byte-identical repeat reached this function with no summary at all
    and was printed as a fresh capture. The repeat fact itself survives compaction as
    ``repeated_frame``, so it is passed in rather than inferred from the summary.
    """
    if isinstance(summary, str) and summary.strip():
        headline = summary.strip()
    elif repeated:
        headline = REPEATED_FRAME_HEADLINE
    else:
        headline = "Browser screenshot captured."
    mapping = coordinate_frame_sentence(frame)
    return f"{headline} {mapping}" if mapping else headline


__all__ = [
    "REPEATED_FRAME_HEADLINE",
    "browser_screenshot_sidecar_text",
    "coordinate_frame_sentence",
]
