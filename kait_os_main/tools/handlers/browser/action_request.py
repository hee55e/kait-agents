from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import json
import math
from pathlib import Path
from typing import Protocol, TypeVar

from kait_os_main.contracts.browser import BrowserActionKind
from kait_os_main.contracts.browser.limits import BROWSER_EVALUATE_MAX_CHARS_LIMIT


ActionRequestT = TypeVar("ActionRequestT")


class ActionTargetFactory(Protocol):
    @classmethod
    def from_payload(cls, payload: object) -> object | None: ...


class ActionRequestFactory(Protocol[ActionRequestT]):
    def __call__(self, **kwargs: object) -> ActionRequestT: ...


class FormFieldFactory(Protocol):
    def __call__(self, **kwargs: object) -> object: ...


def normalize_action_options_from_params(params: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(params, dict):
        return {}
    raw_options = params.get("options")
    return dict(raw_options) if isinstance(raw_options, dict) else {}


def params_without_action_options(params: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(params, dict):
        return {}
    cleaned = dict(params)
    cleaned.pop("options", None)
    return cleaned


def merge_plain_action_options(*sources: dict[str, object]) -> dict[str, object]:
    merged: dict[str, object] = {"evidence": {"screenshot": "off"}}
    for source in sources:
        if not isinstance(source, dict):
            continue
        for section_key, section_value in source.items():
            if isinstance(section_value, dict):
                current = merged.get(section_key)
                merged[section_key] = {
                    **(current if isinstance(current, dict) else {}),
                    **section_value,
                }
            else:
                merged[section_key] = section_value
    return merged


def options_from_request_payload(request: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(request, dict):
        return {}
    raw_options = request.get("options")
    return dict(raw_options) if isinstance(raw_options, dict) else {}


def browser_action_options(
    *,
    params: dict[str, object] | None,
    request: dict[str, object] | None,
) -> dict[str, object]:
    return merge_plain_action_options(
        normalize_action_options_from_params(params),
        options_from_request_payload(request),
    )


def default_action_options_for_kind(kind: BrowserActionKind) -> dict[str, object]:
    if kind.value in {"find", "console"}:
        return {"evidence": {"screenshot": "off"}, "wait": {"mode": "none"}}
    if kind in {
        BrowserActionKind.WAIT,
        BrowserActionKind.SCREENSHOT,
        BrowserActionKind.GET_STATE,
    }:
        return {}
    return {"evidence": {"screenshot": "off"}, "wait": {"mode": "auto"}}


def merge_action_options(kind: BrowserActionKind, *sources: dict[str, object]) -> dict[str, object]:
    merged = default_action_options_for_kind(kind)
    for source in sources:
        if not isinstance(source, dict):
            continue
        for section_key, section_value in source.items():
            if isinstance(section_value, dict):
                current = merged.get(section_key)
                merged[section_key] = {
                    **(current if isinstance(current, dict) else {}),
                    **section_value,
                }
            else:
                merged[section_key] = section_value
    return merged


def normalize_upload_sources(
    *raw_sources: object,
    field_name: str = "sources",
) -> tuple[str, ...]:
    """Normalize public upload file paths without accepting ambiguous source objects."""

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_sources:
        if raw is None or raw == "":
            continue
        items = (raw,) if isinstance(raw, str) else raw
        if not isinstance(items, (list, tuple)):
            raise ValueError(
                f"Browser upload {field_name} must be a string or list of local file path strings"
            )
        for index, item in enumerate(items):
            if item is None or item == "":
                continue
            if not isinstance(item, str):
                raise ValueError(
                    f"Browser upload {field_name}[{index}] must be a local file path string"
                )
            source = item.strip()
            if not source or source in seen:
                continue
            seen.add(source)
            normalized.append(source)
    return tuple(normalized)


# Shared by direct kwargs, request payloads and sequence preflight. New public
# extras stay in kwargs so the existing owner envelope carries them losslessly.
_FEATURE_PARAM_KEYS = (
    "click_count", "operation", "cursor", "limit", "offset", "max_chars",
    "color_scheme", "mobile", "touch", "width", "height", "device_scale_factor",
    "user_agent", "reset", "target_id", "target_generation", "frame_selector",
    "contains", "errors_only",
)


def _bounded_number(params: dict[str, object], key: str, low: float, high: float, *, integer: bool = False) -> None:
    value = params.get(key)
    if value is None:
        return
    expected = int if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, expected) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{key} must be {'an integer' if integer else 'a finite number'} between {low:g} and {high:g}")


def _validate_log_list_filters(kind: str, params: dict[str, object]) -> None:
    if "contains" not in params and "errors_only" not in params:
        return
    lists = params.get("operation", "list") == "list" if kind == "console" else params.get("kind", "list") in {"list", "status"}
    if not lists:
        raise ValueError(f"{kind} contains/errors_only filters apply only to list")
    contains = params.get("contains")
    if contains is not None and (not isinstance(contains, str) or not 1 <= len(contains) <= 200 or not contains.strip()):
        raise ValueError("contains must be a non-blank string of at most 200 characters")
    if "errors_only" in params and not isinstance(params["errors_only"], bool):
        raise ValueError("errors_only must be a boolean")


def validate_browser_feature_params(kind: str, params: dict[str, object]) -> None:
    """Bound public feature parameters without enabling raw/native commands."""
    if kind == "sequence":
        _bounded_number(params, "timeout_ms", 1, 300000, integer=True)
    if kind == "evaluate":
        # Weighted result budget (evaluate_script.py); the default applies when omitted.
        _bounded_number(params, "max_chars", 1, BROWSER_EVALUATE_MAX_CHARS_LIMIT, integer=True)
    if kind in {"click", "double_click"}:
        _bounded_number(params, "click_count", 1, 3, integer=True)
    if kind in {"tab_select", "tab_close", "tab_new"}:
        _bounded_number(params, "target_generation", 1, 2**53 - 1, integer=True)
    if kind in {"resize", "emulate"}:
        for key in ("width", "height"):
            _bounded_number(params, key, 1, 8192 if kind == "emulate" else 10000, integer=True)
    if kind in {"console", "network", "find"}:
        _bounded_number(params, "limit", 1, 50, integer=True)
        _bounded_number(params, "cursor", 0, 2**53 - 1, integer=True)
        _bounded_number(params, "offset", 0, 2097152, integer=True)
        _bounded_number(params, "max_chars", 1, 65536, integer=True)
    if kind == "find" and params.get("frame_selector") is not None:
        raw_frames = params["frame_selector"]
        frames = [raw_frames] if isinstance(raw_frames, str) else raw_frames
        if not isinstance(frames, list) or not 1 <= len(frames) <= 8 or any(not isinstance(frame, str) or not frame.strip() for frame in frames):
            raise ValueError("frame_selector must be a selector string or 1..8 nested selectors")
    if kind == "console" and params.get("operation", "list") not in {"start", "list", "clear", "status"}:
        raise ValueError("console operation must be start, list, clear, or status")
    if kind in {"console", "network"}:
        _validate_log_list_filters(kind, params)
    if kind == "emulate":
        if params.get("color_scheme", "no-preference") not in {"light", "dark", "no-preference"}:
            raise ValueError("color_scheme must be light, dark, or no-preference")
        for key in ("mobile", "touch", "reset"):
            if key in params and not isinstance(params[key], bool):
                raise ValueError(f"{key} must be a boolean")
        _bounded_number(params, "device_scale_factor", 0.5, 3)
        if (params.get("width") is None) != (params.get("height") is None):
            raise ValueError("emulate width and height must be supplied together")
        overrides = {"color_scheme", "mobile", "touch", "width", "height", "device_scale_factor", "user_agent"}
        if params.get("reset") and overrides.intersection(params):
            raise ValueError("emulate reset cannot be combined with overrides")
        if not params.get("reset") and not overrides.intersection(params):
            raise ValueError("emulate requires an override or reset=true")
        user_agent = params.get("user_agent")
        if user_agent is not None and (not isinstance(user_agent, str) or len(user_agent) > 2048 or any(ch in user_agent for ch in "\r\n\0")):
            raise ValueError("user_agent must be at most 2048 characters without control newlines")
    if kind == "record":
        if params.get("operation", "start") not in {"start", "stop", "status"}:
            raise ValueError("record operation must be start, stop, or status")
        _bounded_number(params, "fps", 1, 15, integer=True)
        _bounded_number(params, "duration_seconds", 1, 300)
    if kind == "screenshot":
        _bounded_number(params, "scale", 0.25, 4)
        clip = params.get("clip")
        if clip is not None:
            if not isinstance(clip, dict) or set(clip) != {"x", "y", "width", "height"}:
                raise ValueError("clip requires exactly x, y, width, height")
            for key in ("x", "y"):
                _bounded_number(clip, key, 0, 10000000)
            for key in ("width", "height"):
                _bounded_number(clip, key, 0.1, 10000)


# Public action names the browser shell promotes onto the internal ``act`` lane.
# A promoted model shape (``action="extract", kind="click"``) is validated as the
# action it becomes, so its field set is the promoted action's field set.
DIRECT_BROWSER_ACT_ACTIONS = frozenset(
    {
        "tab_new",
        "tab_select",
        "tab_close",
        "go_back",
        "go_forward",
        "reload",
        "resize",
        "drag_and_drop",
        "console",
        "emulate",
        "find",
        "upload",
        "select",
        "dialog_accept",
        "dialog_dismiss",
        "click",
        "double_click",
        "hover",
        "check",
        "uncheck",
        "type",
        "fill",
        "press",
        "key",
        "keydown",
        "keyup",
        "evaluate",
        "wait",
        "scrollIntoView",
        "scroll",
        "mousewheel",
        "mousemove",
        "mousedown",
        "mouseup",
    }
)


@lru_cache(maxsize=1)
def _public_browser_manifest() -> dict[str, object]:
    return json.loads(
        (Path(__file__).resolve().parents[3] / "utcp/categories/ai_os_runtime/browser/browser.json").read_text(encoding="utf-8")
    )


@lru_cache(maxsize=1)
def public_browser_action_fields() -> dict[str, frozenset[str]]:
    """Accepted flat field names per public action.

    The manifest ``action_contract`` is the single owner of the closed branch
    shape; this projection is what the public call is measured against.
    """
    contract = _public_browser_manifest()["metadata"]["action_contract"]["actions"]
    return {name: frozenset(spec.get("fields") or ()) for name, spec in contract.items()}


@lru_cache(maxsize=1)
def _public_browser_field_union() -> frozenset[str]:
    return frozenset().union(*public_browser_action_fields().values())


# Legacy signature defaults ride on every flat call, so only a caller-chosen value
# is a field claim; ``compact=True`` on a click is the shell's default, not intent.
_PUBLIC_SIGNATURE_DEFAULTS: dict[str, object] = {"interactive": False, "compact": True, "depth": 6}
_UNSET = object()


@lru_cache(maxsize=1)
def _public_browser_branch_validators() -> dict[str, object]:
    from jsonschema import Draft7Validator
    from kait_os_main.core.llm_direct.utils.contracts.tool_schema import sanitize_tool_schema_for_model

    manifest = _public_browser_manifest()
    schema = sanitize_tool_schema_for_model(
        manifest["inputs"], projection_mode="branch_union",
        action_contract=manifest["metadata"]["action_contract"],
    )
    return {branch["properties"]["action"]["enum"][0]: Draft7Validator(branch)
            for branch in schema["properties"]["request"]["oneOf"]}


def _is_legacy_network_route_call(action: str, call: dict[str, object]) -> bool:
    """Route/storage management stays an internal, policy-gated network shape."""
    return (
        action == "network"
        and call.get("kind") not in {None, "list", "response_body"}
        and call.get("session_id") is None
    )


def _public_browser_given_fields(call: dict[str, object]) -> set[str]:
    union = _public_browser_field_union()
    given = {
        key
        for key, value in call.items()
        if value is not None and key in union and _PUBLIC_SIGNATURE_DEFAULTS.get(key, _UNSET) != value
    }
    adaptive = call.get("kwargs")
    if isinstance(adaptive, dict):
        merged = {key: value for key, value in adaptive.items() if key != "_adaptive_kwargs"}
        nested = adaptive.get("_adaptive_kwargs")
        if isinstance(nested, dict):
            for key, value in nested.items():
                merged.setdefault(key, value)
        # A flat call carries no params envelope, so every leftover keyword is a
        # field claim that would otherwise be merged into action params unseen.
        given |= {
            key
            for key, value in merged.items()
            if value is not None and key != "params" and not str(key).startswith("_")
        }
    return given


def validate_public_browser_closed_fields(action: str, call: dict[str, object]) -> None:
    """Reject fields foreign to the action, and unknown flat keywords.

    Only the field SET is closed here. Value/range checks keep their existing
    owners (``validate_browser_feature_params`` and the dispatcher bounds), so
    their error codes and messages are unchanged. The message names the fields
    the action does accept, so a wrong call is self-correcting.
    """
    requested = str(action or "").strip()
    name = requested
    kind = str(call.get("kind") or "").strip()
    if name == "extract" and kind in DIRECT_BROWSER_ACT_ACTIONS:
        name = kind
    accepted = public_browser_action_fields().get(name)
    if accepted is None:
        return
    if call.get("request") is not None or call.get("action_params") is not None or call.get("options") is not None:
        return
    if _is_legacy_network_route_call(name, call):
        return
    given = _public_browser_given_fields(call)
    if name != requested:
        given.discard("kind")  # the promoted action name was carried by ``kind`` itself
    foreign = sorted(given - accepted)
    if foreign:
        raise ValueError(
            f"browser {name} does not accept {foreign}; accepted: {sorted(accepted)}"
        )


def validate_public_browser_feature_call(action: str, call: dict[str, object]) -> None:
    """Enforce the closed manifest branch, then close the field set for every action.

    Internal act/request/action_params calls retain their typed compatibility
    contract; flat public calls have no native/permission escape or foreign fields.
    """
    _validate_public_browser_branch_call(action, call)
    validate_public_browser_closed_fields(action, call)


def _validate_public_browser_branch_call(action: str, call: dict[str, object]) -> None:
    if action == "mousewheel" and (call.get("x") is None) != (call.get("y") is None):
        # Wheel keeps its lenient field path (a ref still scrolls that element);
        # only a half-specified point is rejected instead of pairing with 0,0.
        raise ValueError("Invalid browser mousewheel fields: x and y must be supplied together")
    if action not in {"tabs", "tab_new", "tab_select", "tab_close", "go_back", "go_forward", "reload", "resize", "drag_and_drop", "record", "console", "network", "emulate", "find", "sequence"}:
        return
    if call.get("request") is not None or call.get("action_params") is not None or call.get("options") is not None:
        return
    session = call.get("session_id") or call.get("browser_session_id") or call.get("surface_session_id") or call.get("viewport_id")
    if not session:
        return  # Existing canonical session-required recovery owns this error.
    if _is_legacy_network_route_call(action, call):
        return  # Legacy internal route management remains policy-gated, not public.
    validators = _public_browser_branch_validators()
    validator = validators.get(action)
    if validator is None:
        return
    fields = set().union(*(set(item.schema["properties"]) for item in validators.values()))
    fields -= {"interactive", "compact", "depth"}  # Legacy signature defaults, not caller intent.
    # Validate public signature fields, including foreign-action fields, plus
    # every adaptive kwarg. Internal scope/response controls remain out of band.
    payload = {key: value for key, value in call.items() if key in fields and value is not None}
    payload.update(action=action, session_id=session)
    adaptive = call.get("kwargs")
    if isinstance(adaptive, dict):
        payload.update({key: value for key, value in adaptive.items() if key != "_adaptive_kwargs"})
        nested = adaptive.get("_adaptive_kwargs")
        if isinstance(nested, dict):
            for key, value in nested.items():
                payload.setdefault(key, value)
    if action == "network":
        payload.setdefault("kind", "list")
    if action == "record":
        payload.setdefault("kind", "trace")
        payload.setdefault("operation", "start")
    errors = list(validator.iter_errors(payload))
    if errors:
        raise ValueError(f"Invalid browser {action} fields: {errors[0].message}")


def _field_target_payload(field: dict[str, object]) -> object:
    return field.get("target") or ({"selector": field["selector"]} if field.get("selector") else None)


def build_browser_action_request(
    *,
    request_type: ActionRequestFactory[ActionRequestT],
    target_type: type[ActionTargetFactory],
    form_field_type: FormFieldFactory,
    normalize_id: Callable[[object], str | None],
    request: dict[str, object] | None,
    kind: str | None,
    ref: str | None,
    target: dict[str, object] | None,
    url: str | None,
    x: int | None,
    y: int | None,
    coordinate_space: str | None,
    button: str | None,
    text: str | None,
    key: str | None,
    value: object | None,
    values: list[str] | tuple[str, ...] | None,
    fields: list[dict[str, object]] | tuple[dict[str, object], ...] | None,
    modifiers: list[str] | tuple[str, ...] | None,
    delta_x: int | None,
    delta_y: int | None,
    time_ms: int | None,
    selector: str | None,
    text_gone: str | None,
    timeout_ms: int | None,
    fn: str | None,
    script: str | None,
    repeat: int | None,
    hold_ms: int | None,
    params: dict[str, object] | None,
    include_screenshot: bool,
    basis_frame_id: str | None = None,
) -> ActionRequestT:
    # `value` is the documented single-target fill value (the same thing as `text` for
    # fill). It used to be discarded here while the public description promised it worked.
    if request:
        raw_kind = normalize_id(request.get("kind"))
        if raw_kind is None:
            raise ValueError("request.kind is required")
        action_kind = BrowserActionKind(raw_kind)
        raw_fields = list(request.get("fields") or [])
        request_fill_target = (
            request.get("target")
            if isinstance(request.get("target"), dict)
            else {"selector": request.get("selector")}
            if request.get("selector")
            else None
        )
        if (
            action_kind is BrowserActionKind.FILL
            and not raw_fields
            and (request.get("ref") or request_fill_target)
            and (request.get("text") is not None or request.get("value") is not None)
        ):
            raw_fields = [
                {
                    "ref": request.get("ref"),
                    "target": request_fill_target,
                    "type": "text",
                    "value": (
                        request.get("text")
                        if request.get("text") is not None
                        else request.get("value")
                    ),
                }
            ]
        request_params = dict(request.get("params") or {})
        # Admission and the adapter must see the same tab; never combine conflicting
        # identities or silently fall back to the selected tab for a typed action.
        for key, alias in (("target_id", "targetId"), ("target_generation", "targetGeneration")):
            values_for_key = [
                source[name]
                for source in (params or {}, request, request_params)
                for name in (key, alias)
                if source.get(name) is not None
            ]
            if not values_for_key:
                continue
            first = values_for_key[0]
            if any(type(item) is not type(first) or item != first for item in values_for_key[1:]):
                raise ValueError(f"Conflicting browser {key} values")
            request_params.pop(alias, None)
            request_params[key] = first
        _bounded_number(request_params, "target_generation", 1, 2**53 - 1, integer=True)
        if request_params.get("target_generation") is not None and not normalize_id(request_params.get("target_id")):
            raise ValueError("Browser target_generation requires target_id")
        request_coordinate_space = request.get(
            "coordinate_space",
            request.get("coordinateSpace"),
        )
        if request_coordinate_space is not None:
            request_params.setdefault("coordinate_space", request_coordinate_space)
        request_basis_frame_id = request.get(
            "basis_frame_id",
            request.get("basisFrameId"),
        )
        if request_basis_frame_id is not None:
            request_params.setdefault("basis_frame_id", request_basis_frame_id)
        for param_key in _FEATURE_PARAM_KEYS:
            if request.get(param_key) is not None:
                request_params.setdefault(param_key, request[param_key])
        validate_browser_feature_params(action_kind.value, request_params)
        request_options = merge_action_options(
            action_kind,
            normalize_action_options_from_params(request_params),
            dict(request.get("options")) if isinstance(request.get("options"), dict) else {},
        )
        request_params = params_without_action_options(request_params)
        request_sources = normalize_upload_sources(
            request.get("sources"),
            request_params.pop("sources", None),
            request_params.pop("files", None),
            field_name="request.sources",
        )
        if action_kind is BrowserActionKind.RESIZE:
            for raw_key in ("width", "height", "mode", "preset"):
                if request.get(raw_key) is not None:
                    request_params.setdefault(raw_key, request[raw_key])
        if action_kind in {
            BrowserActionKind.TAB_NEW,
            BrowserActionKind.TAB_SELECT,
            BrowserActionKind.TAB_CLOSE,
        }:
            if request.get("tab") is not None:
                request_params.setdefault("tab", request["tab"])
            tab_text = normalize_id(request.get("text"))
            if (
                action_kind in {BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}
                and request_params.get("tab") is None
                and request_params.get("target_id") is None
                and tab_text is not None
                and tab_text.isdigit()
            ):
                request_params["tab"] = int(tab_text)
        if action_kind is BrowserActionKind.DIALOG_ACCEPT:
            for raw_key, canonical_key in (
                ("prompt_text", "prompt_text"),
                ("promptText", "prompt_text"),
            ):
                if raw_key in request and request[raw_key] is not None:
                    request_params.setdefault(canonical_key, request[raw_key])
            if request.get("text") is not None:
                request_params.setdefault("prompt_text", request["text"])
        if action_kind is BrowserActionKind.DRAG_AND_DROP:
            for raw_key, canonical_key in (
                ("source", "source"),
                ("source_ref", "source_ref"),
                ("sourceRef", "source_ref"),
                ("target", "target"),
                ("target_ref", "target_ref"),
                ("targetRef", "target_ref"),
            ):
                if raw_key in request and request[raw_key] is not None:
                    request_params.setdefault(canonical_key, request[raw_key])
            action_target = None
        else:
            request_target_payload = (
                request.get("target") if isinstance(request.get("target"), dict) else None
            )
            request_selector = request.get("selector")
            if (
                request_target_payload is None
                and request_selector
                and action_kind is not BrowserActionKind.WAIT
            ):
                request_target_payload = {"selector": request_selector}
            action_target = target_type.from_payload(request_target_payload)
        return request_type(
            kind=action_kind,
            url=request.get("url"),
            ref=normalize_id(request.get("ref")),
            target=action_target,
            x=request.get("x"),
            target_generation=request_params.get("target_generation"),
            y=request.get("y"),
            basis_frame_id=request_basis_frame_id,
            button=request.get("button"),
            text=request.get("text"),
            key=request.get("key"),
            values=tuple(request.get("values") or ()),
            sources=request_sources,
            fields=tuple(
                form_field_type(
                    ref=normalize_id(field.get("ref")),
                    type=str(field.get("type", "text") or "text").strip() or "text",
                    value=field.get("value"),
                    target=target_type.from_payload(_field_target_payload(field)),
                )
                for field in raw_fields
                if isinstance(field, dict)
            ),
            modifiers=tuple(request.get("modifiers") or ()),
            delta_x=request.get("delta_x", request.get("deltaX")),
            delta_y=request.get("delta_y", request.get("deltaY")),
            time_ms=request.get("time_ms", request.get("timeMs")),
            selector=request.get("selector"),
            text_gone=request.get("text_gone", request.get("textGone")),
            timeout_ms=request.get("timeout_ms", request.get("timeoutMs")),
            fn=request.get("fn"),
            script=request.get("script"),
            repeat=request.get("repeat"),
            hold_ms=request.get("hold_ms", request.get("holdMs")),
            params=request_params,
            include_screenshot=bool(
                request.get(
                    "include_screenshot",
                    request.get("includeScreenshot", include_screenshot),
                )
            ),
            options=request_options,
        )

    normalized_kind = normalize_id(kind)
    if normalized_kind is None:
        raise ValueError("kind is required when request is omitted")
    action_kind = BrowserActionKind(normalized_kind)
    resolved_fields = list(fields or [])
    fill_target = target or ({"selector": selector} if selector else None)
    if (
        action_kind is BrowserActionKind.FILL
        and not resolved_fields
        and (ref or fill_target)
        and (text is not None or value is not None)
    ):
        resolved_fields = [
            {
                "ref": ref,
                "target": fill_target,
                "type": "text",
                "value": text if text is not None else value,
            }
        ]

    action_params = dict(params or {})
    if coordinate_space is not None:
        action_params.setdefault("coordinate_space", coordinate_space)
    if basis_frame_id is not None:
        action_params.setdefault("basis_frame_id", basis_frame_id)
    validate_browser_feature_params(action_kind.value, action_params)
    action_options = merge_action_options(
        action_kind,
        normalize_action_options_from_params(action_params),
    )
    action_params = params_without_action_options(action_params)
    action_sources = normalize_upload_sources(
        action_params.pop("sources", None),
        action_params.pop("files", None),
        field_name="sources",
    )
    if action_kind is BrowserActionKind.RESIZE:
        if action_params.get("width") is None and x is not None:
            action_params["width"] = x
        if action_params.get("height") is None and y is not None:
            action_params["height"] = y
    if action_kind in {BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}:
        tab_text = normalize_id(text)
        if (
            action_params.get("tab") is None
            and action_params.get("target_id") is None
            and action_params.get("targetId") is None
            and tab_text is not None
            and tab_text.isdigit()
        ):
            action_params["tab"] = int(tab_text)
    if action_kind is BrowserActionKind.DIALOG_ACCEPT and text is not None:
        action_params.setdefault("prompt_text", text)
    if action_kind is BrowserActionKind.DRAG_AND_DROP:
        if target is not None:
            action_params.setdefault("target", target)
        action_target = None
    else:
        action_target_payload = target
        if (
            action_target_payload is None
            and selector
            and action_kind is not BrowserActionKind.WAIT
        ):
            action_target_payload = {"selector": selector}
        action_target = target_type.from_payload(action_target_payload)

    return request_type(
        kind=action_kind,
        url=url,
        ref=normalize_id(ref),
        target=action_target,
        x=x,
        target_generation=action_params.get(
            "target_generation",
            action_params.get("targetGeneration"),
        ),
        y=y,
        basis_frame_id=basis_frame_id,
        button=button,
        text=text,
        key=key,
        values=tuple(values or ()),
        sources=action_sources,
        fields=tuple(
            form_field_type(
                ref=normalize_id(field.get("ref")),
                type=str(field.get("type", "text") or "text").strip() or "text",
                value=field.get("value"),
                target=target_type.from_payload(_field_target_payload(field)),
            )
            for field in resolved_fields
            if isinstance(field, dict)
        ),
        modifiers=tuple(modifiers or ()),
        delta_x=delta_x,
        delta_y=delta_y,
        time_ms=time_ms,
        selector=normalize_id(selector),
        text_gone=text_gone,
        timeout_ms=timeout_ms,
        fn=fn,
        script=script,
        repeat=repeat,
        hold_ms=hold_ms,
        params=action_params,
        include_screenshot=include_screenshot,
        options=action_options,
    )


__all__ = [
    "DIRECT_BROWSER_ACT_ACTIONS",
    "browser_action_options",
    "build_browser_action_request",
    "public_browser_action_fields",
    "validate_public_browser_closed_fields",
]
