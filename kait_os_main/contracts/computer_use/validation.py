"""Closed request validation for the public computer_use action surface.

Moved unchanged from ``services/computer_use/policy.py`` so the shared Tool Gate
(config layer) and the authority validate with one owner. Branch fields and
sequence children come from :data:`ACTION_TRAITS`. This module imports nothing
outside ``kait_os_main.contracts``.

Key names are checked for syntax only (bounded, no control characters, held
keys one at a time). Which chords may be sent - the Windows key, system key
combinations, the secure attention sequence - is the host classifier's and
the neutral policy's decision (``keys.py``), not the validator's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, NoReturn

from .access import parse_access_entries, validate_access_reason
from .actions import ACTION_TRAITS, COMPUTER_USE_SEQUENCE_CHILD_ACTIONS
from .errors import ComputerUseContractError, ComputerUseErrorCode
from .keys import COMPUTER_USE_MODIFIER_NAMES
from .models import ComputerUseAction, ComputerUseActionRequest

# All child actions share the parent's runtime target and observation authority.
_SEQUENCE_ACTIONS = COMPUTER_USE_SEQUENCE_CHILD_ACTIONS
_FIELDS = {action: traits.fields for action, traits in ACTION_TRAITS.items()}
_REQUIRED = {action: traits.required for action, traits in ACTION_TRAITS.items()}

_ELEMENT_OR_COORDINATE = frozenset({
    ComputerUseAction.CLICK,
    ComputerUseAction.DOUBLE_CLICK,
    ComputerUseAction.RIGHT_CLICK,
})
_OPTIONAL_ELEMENT_OR_COORDINATE = frozenset({ComputerUseAction.TYPE})
_MODIFIERS = frozenset(COMPUTER_USE_MODIFIER_NAMES)

@dataclass(frozen=True, slots=True)
class ComputerUseInputLimits:
    max_coordinate: int = 32_767
    max_text_chars: int = 1_000_000
    max_query_chars: int = 10_000
    max_key_chars: int = 128
    max_hotkey_keys: int = 8
    max_scroll_amount: int = 50
    min_duration_ms: int = 100
    max_duration_ms: int = 300_000
    max_snapshot_age_ms: int = 5_000


DEFAULT_COMPUTER_USE_INPUT_LIMITS = ComputerUseInputLimits()


def _invalid(
    message: str,
    *,
    field_name: str | None = None,
    code: ComputerUseErrorCode = ComputerUseErrorCode.INVALID_INPUT,
    details: Mapping[str, Any] | None = None,
) -> NoReturn:
    raise ComputerUseContractError(
        code, message, field_name=field_name, details=dict(details or {})
    )


def _action(value: ComputerUseAction | str) -> ComputerUseAction:
    try:
        return value if isinstance(value, ComputerUseAction) else ComputerUseAction(str(value))
    except ValueError:
        _invalid(
            f"Unsupported Computer Use action: {value!r}",
            field_name="action",
            code=ComputerUseErrorCode.INVALID_ACTION,
        )


def _bounded_text(
    value: Any,
    *,
    field_name: str,
    maximum: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        _invalid(f"{field_name} must be a string", field_name=field_name)
    if not value and not allow_empty:
        _invalid(f"{field_name} must not be empty", field_name=field_name)
    if len(value) > maximum or any(
        ord(char) < 32 and char not in "\r\n\t" for char in value
    ):
        _invalid(f"{field_name} exceeds its safe bound", field_name=field_name)
    return value


def _opaque(value: Any, *, field_name: str, maximum: int) -> str:
    text = _bounded_text(value, field_name=field_name, maximum=maximum)
    if text != text.strip() or any(ord(char) < 32 for char in text):
        _invalid(f"{field_name} must be an opaque reference", field_name=field_name)
    return text


def _integer(
    value: Any, *, field_name: str, minimum: int, maximum: int
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _invalid(f"{field_name} must be an integer", field_name=field_name)
    if not minimum <= value <= maximum:
        _invalid(
            f"{field_name} is outside the allowed range",
            field_name=field_name,
            details={"minimum": minimum, "maximum": maximum},
        )
    return value


def validate_request(
    action: ComputerUseAction | str,
    payload: Mapping[str, Any],
    *,
    limits: ComputerUseInputLimits = DEFAULT_COMPUTER_USE_INPUT_LIMITS,
) -> ComputerUseActionRequest:
    """Validate the exact public action branch and return a closed typed request."""

    normalized_action = _action(action)
    if not isinstance(payload, Mapping):
        _invalid("Computer Use payload must be an object", field_name="payload")
    values = dict(payload)
    unexpected = sorted(set(values) - _FIELDS[normalized_action])
    if unexpected:
        _invalid(
            f"Unsupported fields for action '{normalized_action.value}'",
            field_name="payload",
            details={"unsupported_fields": unexpected},
        )
    for name in ("path", "keys", "region"):
        if name in values and (not isinstance(values[name], (tuple, list)) or not values[name]):
            _invalid(f"{name} must be a non-empty array", field_name=name)
    if "steps" in values:
        steps = values["steps"]
        if not isinstance(steps, (list, tuple)) or not 1 <= len(steps) <= 100:
            _invalid("sequence requires 1..100 steps", field_name="steps")
        typed = []
        for step in steps:
            if not isinstance(step, Mapping) or step.get("action") not in _SEQUENCE_ACTIONS:
                _invalid("Unsupported sequence child action", field_name="steps")
            if set(step) & {"window_ref", "observation_id", "element_ref"}:
                _invalid("Sequence children cannot override shared target/observation", field_name="steps")
            typed.append(validate_request(step["action"], {k: v for k, v in step.items() if k != "action"}, limits=limits))
        values["steps"] = tuple(typed)
    if "apps" in values:
        # list_apps entries only; a name or any other shape is refused here.
        values["apps"] = parse_access_entries(values["apps"])
    if "reason" in values:
        values["reason"] = validate_access_reason(values["reason"])
    request = ComputerUseActionRequest(action=normalized_action, **values)
    validate_windows_computer_use_request(request, limits=limits)
    return request


def validate_windows_computer_use_request(
    request: ComputerUseActionRequest,
    *,
    limits: ComputerUseInputLimits = DEFAULT_COMPUTER_USE_INPUT_LIMITS,
) -> None:
    if not isinstance(request, ComputerUseActionRequest):
        _invalid("request must be a ComputerUseActionRequest", field_name="request")
    payload = request.to_dict()
    provided = set(payload) - {"action"}
    unexpected = provided - _FIELDS[request.action]
    missing = _REQUIRED.get(request.action, frozenset()) - provided
    if unexpected or missing:
        _invalid(
            f"Invalid fields for action '{request.action.value}'",
            details={
                "unsupported_fields": sorted(unexpected),
                "missing_fields": sorted(missing),
            },
        )
    for name, maximum in (
        ("app_ref", 256), ("window_ref", 256),
        ("observation_id", 128), ("element_ref", 128), ("frame_id", 128), ("monitor_id", 256),
    ):
        value = getattr(request, name)
        if value is not None:
            _opaque(value, field_name=name, maximum=maximum)
    if request.code is not None:
        _bounded_text(request.code, field_name="code", maximum=65_536)
        if not request.code.strip() or len(request.code.encode("utf-8")) > 65_536:
            _invalid("code must contain JavaScript within 65536 UTF-8 bytes", field_name="code")
    if request.timeout_ms is not None:
        _integer(request.timeout_ms, field_name="timeout_ms", minimum=100, maximum=300_000)
    if request.text_mode is not None:
        if request.text_mode not in {"unicode", "physical"}:
            _invalid("text_mode must be unicode or physical", field_name="text_mode")
        if request.text_mode == "physical" and (
            request.delivery == "background"
            or (request.element_ref is not None and request.delivery != "visible")
        ):
            _invalid("physical typing requires visible delivery", field_name="text_mode")
    if request.query is not None:
        _bounded_text(
            request.query,
            field_name="query",
            maximum=limits.max_query_chars,
            allow_empty=True,
        )

    if request.executable_path is not None:
        _bounded_text(
            request.executable_path,
            field_name="executable_path",
            maximum=32_767,
        )
    if request.action is ComputerUseAction.LAUNCH:
        if (request.app_ref is None) == (request.executable_path is None):
            _invalid(
                "Launch requires exactly one of app_ref or executable_path",
                field_name="payload",
            )
    if request.mouse_button is not None and request.mouse_button not in {
        "left",
        "right",
        "middle", "x1", "x2",
    }:
        _invalid(
            "mouse_button must be left, right, middle, x1, or x2",
            field_name="mouse_button",
        )
    if request.click_count is not None:
        _integer(
            request.click_count,
            field_name="click_count",
            minimum=1,
            maximum=3,
        )
    if request.action in _ELEMENT_OR_COORDINATE:
        element_mode = request.element_ref is not None
        coordinate_mode = request.x is not None and request.y is not None
        partial_coordinates = (request.x is None) != (request.y is None)
        if partial_coordinates or element_mode == coordinate_mode:
            _invalid(
                "Action requires exactly one of element_ref or the x/y coordinate pair"
            )

    if request.action in _OPTIONAL_ELEMENT_OR_COORDINATE:
        element_mode = request.element_ref is not None
        coordinate_mode = request.x is not None and request.y is not None
        partial_coordinates = (request.x is None) != (request.y is None)
        if partial_coordinates or (element_mode and coordinate_mode):
            _invalid(
                "Action accepts at most one of element_ref or the x/y coordinate pair"
            )
    if request.coordinate_space is not None and request.coordinate_space != "image_pixel":
        _invalid("Unsupported screen coordinate space", field_name="coordinate_space")
    coordinate_names = ("x", "y", "from_x", "from_y", "to_x", "to_y")
    for name in coordinate_names:
        if getattr(request, name) is not None:
            _integer(
                getattr(request, name),
                field_name=name,
                minimum=0,
                maximum=limits.max_coordinate,
            )
    if request.text is not None:
        _bounded_text(request.text, field_name="text", maximum=limits.max_text_chars)
    if request.value is not None:
        _bounded_text(
            request.value,
            field_name="value",
            maximum=limits.max_text_chars,
            allow_empty=True,
        )
    if request.key is not None:
        _opaque(request.key, field_name="key", maximum=limits.max_key_chars)
    if request.keys:
        if not (1 if request.action is ComputerUseAction.HOLD_KEY else 2) <= len(request.keys) <= limits.max_hotkey_keys:
            _invalid(
                f"Hotkey must contain 2..{limits.max_hotkey_keys} unique keys",
                field_name="keys",
            )
        normalized: list[str] = []
        for key in request.keys:
            item = _opaque(key, field_name="keys", maximum=limits.max_key_chars)
            normalized.append(item.casefold())
        if len(set(normalized)) != len(normalized):
            _invalid("Hotkey keys must be unique", field_name="keys")
    if request.direction is not None and request.direction not in {"up", "down", "left", "right"}:
        _invalid("direction must be up, down, left, or right", field_name="direction")
    if request.amount is not None:
        _integer(
            request.amount,
            field_name="amount",
            minimum=1,
            maximum=limits.max_scroll_amount,
        )
    if request.scroll_by is not None and request.scroll_by not in {"line", "page"}:
        _invalid("scroll_by must be line or page", field_name="scroll_by")
    if request.action is ComputerUseAction.SCROLL:
        if (request.x is None) != (request.y is None):
            _invalid("Scroll coordinates must provide both x and y")
        if request.element_ref is not None:
            if request.x is not None or request.y is not None:
                _invalid("Element scroll cannot also target coordinates")
            if request.scroll_by != "page":
                _invalid("The pinned UIA element scroll path requires scroll_by=page")
    if request.duration_ms is not None:
        _integer(
            request.duration_ms,
            field_name="duration_ms",
            minimum=1 if request.action in {ComputerUseAction.HOLD_KEY, ComputerUseAction.MOUSE_HOLD, ComputerUseAction.MOUSE_MOVE} or request.path else limits.min_duration_ms,
            maximum=limits.max_duration_ms,
        )
    if request.action is ComputerUseAction.MOUSE_MOVE_RELATIVE:
        for axis in ("dx", "dy"):
            _integer(getattr(request, axis), field_name=axis, minimum=-32768, maximum=32767)
        if request.dx == 0 and request.dy == 0:
            _invalid("Relative movement requires a non-zero delta")
        if request.delivery == "background":
            _invalid("Relative movement requires guarded visible delivery", field_name="delivery")
    if request.delivery is not None and request.delivery not in {"visible", "background"}:
        _invalid("delivery must be visible or background", field_name="delivery")
    if request.action is ComputerUseAction.SET_VALUE and request.delivery == "visible":
        _invalid("set_value requires exact UIA background delivery; use type for visible text input", field_name="delivery")
    if (request.action is ComputerUseAction.DRAG and request.delivery == "background"
            and request.duration_ms is not None and request.duration_ms > 10_000):
        _invalid("The background drag backend supports at most 10000 ms; use visible delivery for longer drags",
                 field_name="duration_ms")
    if request.repeat is not None:
        _integer(request.repeat, field_name="repeat", minimum=1, maximum=100)
    if len(request.modifiers) > 8:
        _invalid("At most 8 modifiers", field_name="modifiers")
    normalized_modifiers = []
    for modifier in request.modifiers:
        item = _opaque(modifier, field_name="modifiers", maximum=limits.max_key_chars).casefold()
        if item not in _MODIFIERS:
            _invalid("Unsupported modifier", field_name="modifiers")
        normalized_modifiers.append(item)
    if len(set(normalized_modifiers)) != len(normalized_modifiers):
        _invalid("Modifiers must be unique", field_name="modifiers")
    if request.action in {ComputerUseAction.MOUSE_MOVE, ComputerUseAction.MOUSE_DOWN, ComputerUseAction.MOUSE_HOLD}:
        if (request.x is None) != (request.y is None):
            _invalid("Coordinates require both x and y")
    if request.action is ComputerUseAction.HOLD_KEY and (bool(request.key) == bool(request.keys)):
        _invalid("hold_key requires exactly one of key or keys")
    if request.action in {ComputerUseAction.KEY_DOWN, ComputerUseAction.KEY_UP, ComputerUseAction.HOLD_KEY}:
        if any("+" in key for key in ((request.key,) if request.key else request.keys)):
            _invalid("Held keys must be individual key names")
    if request.path:
        if not 2 <= len(request.path) <= 1000:
            _invalid("path requires 2..1000 timed points", field_name="path")
        previous = -1
        for point in request.path:
            if not isinstance(point, dict) or set(point) != {"x", "y", "t_ms"}:
                # Name the exact shape and what was actually given, so a caller
                # that omitted t_ms can self-correct from the error alone instead
                # of re-reading the schema ($defs.path already requires t_ms).
                given = sorted(point) if isinstance(point, dict) else type(point).__name__
                _invalid(
                    "Each path point must be exactly {\"x\": int, \"y\": int, \"t_ms\": int}; "
                    f"t_ms is required and the first point must start at 0. Got keys: {given}",
                    field_name="path",
                )
            for axis in ("x", "y"):
                _integer(point[axis], field_name="path", minimum=0, maximum=limits.max_coordinate)
            _integer(point["t_ms"], field_name="path", minimum=0, maximum=limits.max_duration_ms)
            if point["t_ms"] <= previous or (previous == -1 and point["t_ms"] != 0):
                _invalid("path times must start at 0 and strictly increase", field_name="path")
            previous = point["t_ms"]
        if request.duration_ms is not None:
            _invalid("Timed path cannot also specify duration_ms")
    if request.action in {ComputerUseAction.DRAG, ComputerUseAction.MOUSE_MOVE}:
        names = ("from_x", "from_y", "to_x", "to_y") if request.action is ComputerUseAction.DRAG else ("x", "y")
        coordinates = [getattr(request, name) is not None for name in names]
        if (bool(request.path) and any(coordinates)) or (not request.path and not all(coordinates)):
            _invalid("Provide exactly one complete coordinate form or timed path")
    if request.action is ComputerUseAction.ZOOM:
        if len(request.region) != 4:
            _invalid("region requires x0,y0,x1,y1", field_name="region")
        for value in request.region:
            _integer(value, field_name="region", minimum=0, maximum=limits.max_coordinate)
        x0, y0, x1, y1 = request.region
        if x0 >= x1 or y0 >= y1:
            _invalid("region must have positive area", field_name="region")
    if request.action is ComputerUseAction.SEQUENCE:
        if not 1 <= len(request.steps) <= 100:
            _invalid("sequence requires 1..100 steps", field_name="steps")
        duration = 0
        for step in request.steps:
            if step.action not in _SEQUENCE_ACTIONS or any((step.window_ref, step.observation_id, step.element_ref)):
                _invalid("Invalid sequence child or target override", field_name="steps")
            validate_windows_computer_use_request(step, limits=limits)
            duration += step.path[-1]["t_ms"] if step.path else (step.duration_ms if step.duration_ms is not None else 500 if step.action in {ComputerUseAction.WAIT, ComputerUseAction.DRAG} else 0)
        if duration > limits.max_duration_ms:
            _invalid("Sequence aggregate duration exceeds 300000ms", field_name="steps")
    if request.start_minimized is not None and not isinstance(request.start_minimized, bool):
        _invalid("start_minimized must be a boolean", field_name="start_minimized")
    if request.action is ComputerUseAction.REQUEST_ACCESS:
        parse_access_entries(request.apps)
    if request.reason is not None:
        validate_access_reason(request.reason)


__all__ = [
    "DEFAULT_COMPUTER_USE_INPUT_LIMITS",
    "ComputerUseInputLimits",
    "validate_request",
    "validate_windows_computer_use_request",
]
