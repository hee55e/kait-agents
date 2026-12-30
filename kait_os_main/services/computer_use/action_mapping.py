"""Closed mapping from public Computer Use actions to reviewed Cua tools."""

from __future__ import annotations

from typing import Any

from kait_os_main.contracts.computer_use.errors import (
    ComputerUseContractError,
    ComputerUseErrorCode,
)
from .session_state import ElementBinding, ObservationBinding, WindowBinding
from .windows_keys import driver_key_name

POINTER_ACTIONS = frozenset({"click", "double_click", "right_click"})
# Actions the background (UIA/Cua) transport can deliver. This is not the input
# vocabulary: that is COMPUTER_USE_INPUT_ACTIONS derived from ACTION_TRAITS.
BACKGROUND_DELIVERABLE_ACTIONS = frozenset(
    {
        "click",
        "double_click",
        "right_click",
        "type",
        "keypress",
        "hotkey",
        "scroll",
        "drag",
        "set_value",
    }
)


def _target_element(
    request: dict[str, Any],
    observation: ObservationBinding,
) -> ElementBinding | None:
    element_ref = request.get("element_ref")
    if element_ref is None:
        return None
    element = observation.elements.get(str(element_ref))
    if element is None:
        raise ValueError("ELEMENT_REF_STALE")
    return element


def _element_arguments(
    element: ElementBinding,
    *,
    window: WindowBinding,
) -> dict[str, Any]:
    if element.element_token:
        return {"element_token": element.element_token}
    if element.element_index is None:
        raise ValueError("ELEMENT_REF_UNADDRESSABLE")
    return {
        "element_index": element.element_index,
        "pid": window.pid,
        "window_id": window.window_id,
    }


def _driver_chord(value: Any, *, field_name: str) -> str:
    """One ``+``-joined chord in the driver's own key names, or a refusal.

    Only the driver's documented vocabulary goes out (``windows_keys.
    driver_key_name``); any other name is refused here, before the driver is
    called, instead of being passed through for the driver to interpret.
    """
    parts = str(value).split("+")
    translated = [driver_key_name(part) for part in parts]
    if any(name is None for name in translated):
        raise ComputerUseContractError(
            ComputerUseErrorCode.INVALID_INPUT,
            "A key name in this input has no background (driver) equivalent; nothing was sent.",
            field_name=field_name,
            hint="Background keys are return, tab, escape, the arrows, space, delete, home, end, "
            "pageup, pagedown, f1-f12, one letter or digit and ctrl/shift/alt/win; use visible "
            "delivery for other keys.",
            details={"cause": "key_name_unsupported", "delivery": "background"},
        )
    return "+".join(name for name in translated if name is not None)


def _window_point(request: dict[str, Any], x_key: str, y_key: str) -> tuple[int, int]:
    """Return Cua window-local screenshot pixels without desktop translation."""

    return int(request[x_key]), int(request[y_key])


def build_cua_action(
    *,
    public_action: str,
    request: dict[str, Any],
    driver_session_id: str,
    window: WindowBinding,
    observation: ObservationBinding,
    delivery_mode: str,
) -> tuple[str, dict[str, Any], ElementBinding | None]:
    """Return the only allowed Cua tool/argument mapping for one public action."""

    # The reviewed Cua/UIA transport is not the generic visible input engine.
    # Never acknowledge a reduced gesture after dropping public semantics.
    unsupported = []
    if public_action not in BACKGROUND_DELIVERABLE_ACTIONS:
        unsupported.append("action")
    if request.get("modifiers"):
        unsupported.append("modifiers")
    if request.get("path"):
        unsupported.append("path")
    if request.get("repeat", 1) not in (None, 1):
        unsupported.append("repeat")
    if request.get("mouse_button") in {"x1", "x2"}:
        unsupported.append("mouse_button")
    if unsupported:
        raise ComputerUseContractError(
            ComputerUseErrorCode.INVALID_INPUT,
            "The background input backend cannot preserve this gesture; use explicit visible delivery when authorized.",
            details={"unsupported_fields": unsupported, "delivery": "background"},
        )
    if delivery_mode not in {"background", "foreground"}:
        raise ValueError("INVALID_DELIVERY_MODE")

    common = {
        "session": driver_session_id,
        "scope": "window",
        "pid": window.pid,
        "window_id": window.window_id,
        "delivery_mode": delivery_mode,
    }
    element = _target_element(request, observation)

    if public_action in POINTER_ACTIONS:
        arguments = dict(common)
        button = str(request.get("mouse_button") or "left").casefold()
        count = int(request.get("click_count") or 1)
        if public_action == "right_click":
            button = "right"
        if public_action == "double_click":
            count = 2
        arguments.update(
            {
                "button": button,
                "count": count,
            },
        )
        if element is not None:
            arguments.update(_element_arguments(element, window=window))
        else:
            arguments["x"], arguments["y"] = _window_point(request, "x", "y")
        return "click", arguments, element

    if public_action == "type":
        arguments = dict(common)
        arguments["text"] = str(request["text"])
        arguments["delay_ms"] = 30
        if element is not None:
            arguments.update(_element_arguments(element, window=window))
        elif request.get("x") is not None and request.get("y") is not None:
            arguments["x"], arguments["y"] = _window_point(request, "x", "y")
        return "type_text", arguments, element

    # The chord was already admitted by the neutral policy; the driver gets
    # its own names for exactly the keys that were judged, or nothing.
    if public_action == "keypress":
        arguments = dict(common)
        arguments["key"] = _driver_chord(request["key"], field_name="key")
        return "press_key", arguments, None

    if public_action == "hotkey":
        arguments = dict(common)
        arguments["keys"] = [_driver_chord(key, field_name="keys") for key in request["keys"]]
        return "hotkey", arguments, None

    if public_action == "scroll":
        arguments = dict(common)
        arguments.update(
            {
                "direction": str(request["direction"]),
                "amount": int(request.get("amount", 1)),
                "by": str(request.get("scroll_by", "line")),
            },
        )
        if element is not None:
            arguments.update(_element_arguments(element, window=window))
        elif "x" in request and "y" in request:
            arguments["x"], arguments["y"] = _window_point(request, "x", "y")
        return "scroll", arguments, element

    if public_action == "drag":
        arguments = dict(common)
        arguments.update(
            {
                "from_x": _window_point(request, "from_x", "from_y")[0],
                "from_y": _window_point(request, "from_x", "from_y")[1],
                "to_x": _window_point(request, "to_x", "to_y")[0],
                "to_y": _window_point(request, "to_x", "to_y")[1],
                "button": str(request.get("mouse_button") or "left"),
                "duration_ms": int(request.get("duration_ms", 500)),
                "steps": 20,
            },
        )
        return "drag", arguments, None

    if public_action == "set_value":
        if element is None:
            raise ValueError("ELEMENT_REF_REQUIRED")
        arguments = {
            "session": driver_session_id,
            "pid": window.pid,
            "window_id": window.window_id,
            "value": str(request["value"]),
        }
        arguments.update(_element_arguments(element, window=window))
        return "set_value", arguments, element

    raise ValueError("UNSUPPORTED_INPUT_ACTION")


__all__ = ["BACKGROUND_DELIVERABLE_ACTIONS", "POINTER_ACTIONS", "build_cua_action"]
