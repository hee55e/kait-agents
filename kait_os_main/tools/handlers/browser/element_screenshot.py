"""Element screenshot orchestration facts (F6a′ element capture).

Playwright's ``locator.screenshot`` waits for the element box to settle and then
captures it. KAIT has no single primitive for that, so the public action is
composed: scroll the element into view, capture, then measure the element again
and only trust the image if the box did not move. A layout shift between the two
steps is the 2026-09-22 hover-menu defect family; reporting the wrong pixels as
"the element" would be exactly the fake success this contract forbids.

The intersection with the capture's own DOM viewport belongs to the artifact
owner (``services/browser/runtime_artifacts``), because only the artifact knows
which viewport its pixels were measured in.
"""

from __future__ import annotations

# A sub-pixel difference is rounding, not a layout shift.
ELEMENT_RECT_MOVE_TOLERANCE_CSS_PX = 1.0

_RECT_KEYS = ("left", "top", "width", "height")


def browser_element_screenshot_requested(
    *,
    ref: object,
    selector: object,
    target: object,
) -> bool:
    """``screenshot`` with an element named on it captures only that element."""
    return bool(ref) or bool(selector) or bool(target)


def _rect_from_mapping(value: object) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    rect: dict[str, float] = {}
    for key in _RECT_KEYS:
        raw = value.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        rect[key] = float(raw)
    if rect["width"] <= 0 or rect["height"] <= 0:
        return None
    return rect


def element_rect_from_action_result(result_payload: object) -> dict[str, float] | None:
    """The element's DOM rect as the scrollIntoView result reports it.

    ``element_rect`` is the unclamped truth; ``resolved_target`` is the pointer
    projection and is used only as a fallback for a runtime that has not learned
    to report the rect yet.
    """

    if not isinstance(result_payload, dict):
        return None
    if result_payload.get("success") is False:
        return None
    payload = result_payload.get("payload")
    payload = payload if isinstance(payload, dict) else result_payload
    rect = _rect_from_mapping(payload.get("element_rect"))
    if rect is not None:
        return rect
    resolved = payload.get("resolved_target")
    return _rect_from_mapping(resolved) if isinstance(resolved, dict) else None


def element_rect_moved(
    before: dict[str, float],
    after: dict[str, float] | None,
    *,
    tolerance: float = ELEMENT_RECT_MOVE_TOLERANCE_CSS_PX,
) -> bool:
    if after is None:
        return True
    return any(abs(before[key] - after[key]) > tolerance for key in _RECT_KEYS)


def element_scroll_side_effect_started(result_payload: object) -> bool:
    """Did the scroll-into-view step already move the page?

    An element capture scrolls before it captures - that is why the Tool Gate
    evaluates it under the ``act`` family too - so a failure after that step is
    not side-effect free: in ``user_chrome`` the Owner's own tab has already
    moved. The runtime's own ``side_effect_started`` wins whenever it reports
    one; otherwise a scroll that succeeded touched the page and a target that
    never resolved did not.
    """

    payload = result_payload if isinstance(result_payload, dict) else {}
    nested = payload.get("payload")
    for source in (nested if isinstance(nested, dict) else {}, payload):
        reported = source.get("side_effect_started")
        if isinstance(reported, bool):
            return reported
    return payload.get("success") is True


def element_screenshot_unresolved_response(
    action: str,
    result_payload: object,
    *,
    already_moved: bool = False,
) -> dict[str, object]:
    """The element never produced a usable box, so no image was described.

    ``already_moved`` is the caller's own knowledge that an earlier pass of the
    re-aim loop had scrolled the page (and captured) before this pass lost the
    target. The runtime only reports the call that just failed, so without it a
    second-pass loss would claim the page was never touched.
    """

    payload = result_payload if isinstance(result_payload, dict) else {}
    nested = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    error_code = nested.get("error_code") or payload.get("error_code") or "browser_target_not_visible"
    error = nested.get("error") or payload.get("error") or (
        "The element could not be resolved to a visible box to capture."
    )
    return {
        "ok": False,
        "action": action,
        "summary": "Browser screenshot capture failed.",
        "error": str(error),
        "error_code": str(error_code),
        "side_effect_started": already_moved or element_scroll_side_effect_started(result_payload),
        "recovery": {
            "next_action": "snapshot",
            "safe_retry": True,
            "hint": "Take a snapshot, then retry with a current ref, or capture the viewport without ref/selector/target.",
        },
    }


def element_screenshot_moved_response(
    action: str,
    *,
    before: dict[str, float],
    after: dict[str, float] | None,
) -> dict[str, object]:
    """The page moved the element between the capture and the verification.

    Reaching here means the scroll-into-view step succeeded twice, so the page
    has certainly been scrolled; the failure is honest about that even though
    retrying is safe.
    """
    return {
        "ok": False,
        "action": action,
        "summary": "Browser screenshot capture failed.",
        "error": (
            "The element moved while it was being captured, so the image would not be the element."
        ),
        "error_code": "browser_target_moved",
        "side_effect_started": True,
        "element": {"box_before": dict(before), "box_after": dict(after) if after else None},
        "recovery": {
            "next_action": "wait_for_the_page_to_settle_then_retry",
            "safe_retry": True,
            "hint": "Wait for animation/layout to settle (or capture the whole viewport) and take the screenshot again.",
        },
    }


__all__ = [
    "ELEMENT_RECT_MOVE_TOLERANCE_CSS_PX",
    "browser_element_screenshot_requested",
    "element_rect_from_action_result",
    "element_rect_moved",
    "element_screenshot_moved_response",
    "element_screenshot_unresolved_response",
    "element_scroll_side_effect_started",
]
