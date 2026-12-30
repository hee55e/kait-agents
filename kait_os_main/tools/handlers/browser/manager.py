"""Unified browser tool entrypoint built on BrowserAuthorityService."""

from __future__ import annotations

import logging
from inspect import Parameter, signature
import httpx
from typing import Any

from kait_os_main.contracts.browser import (
    BROWSER_EXTRACT_LIMIT_KINDS,
    BrowserLimitValidationError,
    resolve_browser_command_budget_violation,
    resolve_browser_command_queue_deadline_seconds,
    resolve_browser_operation_transport_timeout_seconds,
    resolve_browser_overview_params,
)

import kait_os_main.services.browser as browser_service_module
from kait_os_main.services.browser.command_lane import (
    BrowserCommandQueueRejected,
    assert_browser_command_target_aliases_converge,
    browser_command_lane,
    canonical_browser_runtime_alias,
    command_targets_viewport_alias_only,
    resolve_browser_command_lane,
    resolve_viewport_alias_runtime_id,
)
from kait_os_main.services.browser.command_owner import (
    BROWSER_COMMAND_ARG_NAMES,
    BrowserCommandEnvelopeError,
    BrowserCommandOwnerError,
    build_browser_command_envelope,
    execute_browser_command_on_owner,
    is_browser_command_owner_local,
    resolve_browser_command_owner_route,
)
from kait_os_main.services.browser.interaction import BrowserTargetUnavailableError
from kait_os_main.services.browser.navigation_guard import (
    BrowserNavigationGuardViolation,
    fixup_public_navigation_url,
)
from kait_os_main.services.system.config_provider import load_browser_config

from .context import resolve_browser_tool_scope
from .dispatcher import dispatch_browser_tool_action
from . import response_compaction
from .action_request import (
    DIRECT_BROWSER_ACT_ACTIONS,
    validate_browser_feature_params,
    validate_public_browser_feature_call,
)

__all__ = ["browser"]

# Test/mocking seam: keep the public authority factory symbol stable while
# routing production calls through the cached singleton getter.
BrowserAuthorityService = browser_service_module.BrowserAuthorityService


logger = logging.getLogger(__name__)


def _merge_browser_error_details(details: dict[str, Any], raw: Any) -> None:
    if raw is None:
        return
    if isinstance(raw, dict):
        for key, value in raw.items():
            if value is not None:
                details[key] = value
        return
    details["detail"] = raw


def _browser_error_response(
    *,
    action: str,
    error: Exception,
    error_code: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error_obj: dict[str, Any] = {"code": error_code, "message": str(error)}
    payload: dict[str, Any] = {
        "ok": False,
        "action": action,
    }
    extra_payload = dict(extra or {})

    extra_code = extra_payload.pop("error_code", None)
    if extra_code:
        error_obj["code"] = str(extra_code)
    extra_error = extra_payload.pop("error", None)
    if isinstance(extra_error, dict):
        extra_message = extra_error.get("message") or extra_error.get("error_message") or extra_error.get("error")
        extra_nested_code = extra_error.get("code") or extra_error.get("error_code")
        if extra_nested_code:
            error_obj["code"] = str(extra_nested_code)
        if extra_message:
            error_obj["message"] = str(extra_message)
    elif extra_error:
        error_obj["message"] = str(extra_error)

    details: dict[str, Any] = {}
    for detail_key in ("details", "detail", "error_details", "error_detail"):
        if detail_key in extra_payload:
            _merge_browser_error_details(details, extra_payload.pop(detail_key))
    for detail_key in ("url", "reason", "requested_url", "resolved_url"):
        if detail_key in extra_payload:
            _merge_browser_error_details(details, {detail_key: extra_payload.pop(detail_key)})
    hint = extra_payload.pop("hint", None)
    if hint:
        error_obj["hint"] = str(hint)
    error_type = extra_payload.pop("error_type", None) or extra_payload.pop("type", None)
    if error_type:
        error_obj["type"] = str(error_type)
    retryable = extra_payload.pop("retryable", None)
    if isinstance(retryable, bool):
        error_obj["retryable"] = retryable
    retry_after_ms = extra_payload.pop("retry_after_ms", None)
    if isinstance(retry_after_ms, int) and retry_after_ms >= 0:
        error_obj["retry_after_ms"] = retry_after_ms
    if details:
        error_obj["details"] = details

    payload["error"] = error_obj
    payload.update(extra_payload)
    return payload


def _browser_session_required_recovery() -> dict[str, Any]:
    return {
        "recovery": {
            "safe_retry": True,
            "next_actions": [
                {"action": "open", "required": ["url"], "then": "retry with returned session_id"},
                {"action": "retry_with_explicit_session", "required": ["session_id"]},
            ],
            "hint": (
                "No AI-owned browser control session was selected. Existing subscribed/user tabs are not control "
                "sessions. Open/start a browser session and pass its returned session_id explicitly."
            ),
        }
    }


def _browser_scope_diagnostic_summary(diagnostics: Any) -> dict[str, Any] | None:
    if not isinstance(diagnostics, dict):
        return None
    summary: dict[str, Any] = {}
    for key in ("scoped_counts", "process_local_counts"):
        value = diagnostics.get(key)
        if isinstance(value, dict):
            summary[key] = dict(value)
    for key in ("matches_session_hint", "session_hint_matches_scoped_session"):
        if isinstance(diagnostics.get(key), bool):
            summary[key] = diagnostics[key]
    for key in ("session_hint_any_scope_sessions", "same_user_any_scope_sessions"):
        value = diagnostics.get(key)
        if isinstance(value, list):
            summary[f"{key}_count"] = len(value)
    return summary or None


def _browser_scope_diagnostic_extra(diagnostics: Any, *, include_scope_diagnostics: bool) -> dict[str, Any] | None:
    if not isinstance(diagnostics, dict):
        return None
    if include_scope_diagnostics:
        return {"scope_diagnostics": diagnostics}
    summary = _browser_scope_diagnostic_summary(diagnostics)
    return {"diagnostic_summary": summary} if summary else None


def _is_browser_session_required_error(error: Exception) -> bool:
    normalized = str(error).lower()
    return (
        "session_id is required" in normalized
        or "browser_session_id, surface_session_id, or viewport_id is required" in normalized
    )


def _browser_invalid_ref_recovery(error: LookupError) -> dict[str, Any] | None:
    error_text = str(error)
    normalized = error_text.lower()
    if not (
        "not found in latest snapshot" in normalized
        or "no cached snapshot found" in normalized
        or "ref-based act" in normalized
    ):
        return None
    return {
        "recovery": {
            "next_action": "snapshot",
            "safe_retry": True,
            "hint": "Run browser.snapshot again, then retry with the new ref.",
        }
    }


async def _collect_browser_scope_diagnostics(
    *,
    service: Any,
    scope: Any,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
) -> dict[str, Any] | None:
    collect = getattr(service, "collect_scope_diagnostics", None)
    if not callable(collect):
        return None
    session_hint = browser_session_id or surface_session_id or viewport_id
    return await collect(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        session_hint=session_hint,
    )


def _merge_adaptive_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(kwargs)
    adaptive = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive, dict):
        for key, value in adaptive.items():
            normalized.setdefault(str(key), value)
    return normalized


def _request_text_field(request: dict[str, Any] | None, key: str) -> str | None:
    if not isinstance(request, dict):
        return None
    return _coerce_browser_text_identifier(request.get(key))


def _coerce_browser_text_identifier(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        for key in (
            "browser_session_id",
            "session_id",
            "surface_session_id",
            "viewport_id",
            "id",
            "value",
        ):
            nested = _coerce_browser_text_identifier(value.get(key))
            if nested is not None:
                return nested
        return None
    text = str(value).strip()
    return text or None


# The public call-shape owner defines this set, because closed field validation
# has to measure a promoted model shape against the action it actually becomes.
_DIRECT_BROWSER_ACT_ACTIONS = DIRECT_BROWSER_ACT_ACTIONS
_DIRECT_BROWSER_ACT_ACTIONS_NORMALIZED = frozenset(action.lower() for action in _DIRECT_BROWSER_ACT_ACTIONS)


def _direct_browser_public_action_name(action: str | None) -> str | None:
    normalized = str(action or "").strip()
    return normalized if normalized in _DIRECT_BROWSER_ACT_ACTIONS else None


def _restore_direct_browser_public_action(
    response: dict[str, Any],
    *,
    public_action: str | None,
) -> dict[str, Any]:
    if not public_action or not isinstance(response, dict):
        return response
    restored = dict(response)
    restored["action"] = public_action
    return restored


def _finalize_browser_response_preserving_diagnostics(response: dict[str, Any], **options: Any) -> dict[str, Any]:
    """Compatibility call site; the canonical finalizer owns safe diagnostics.

    Never restore an entire raw result here: bounded diagnostic leaf protection
    and credential redaction must have the same owner for every public route.
    """
    return response_compaction.finalize_browser_tool_response(response, **options)


def _coerce_browser_kind_from_model_shape(action: str | None, kind: str | None) -> str | None:
    normalized_action = str(action or "").strip()
    if normalized_action in _DIRECT_BROWSER_ACT_ACTIONS:
        return normalized_action
    return kind


def _coerce_browser_action_from_model_shape(
    action: str | None,
    kind: str | None,
    url: str | None,
    *,
    session_id: str | None = None,
    viewport_id: str | None = None,
    browser_session_id: str | None = None,
    surface_session_id: str | None = None,
) -> str | None:
    normalized_action = str(action or "").strip().lower()
    normalized_kind = str(kind or "").strip()
    if normalized_action in _DIRECT_BROWSER_ACT_ACTIONS_NORMALIZED:
        return "act"
    if normalized_action == "navigate" and url and not any(
        _coerce_browser_text_identifier(value)
        for value in (session_id, viewport_id, browser_session_id, surface_session_id)
    ):
        return "open"
    if normalized_action == "extract" and normalized_kind in _DIRECT_BROWSER_ACT_ACTIONS:
        return "act"
    return action


def _allows_safe_implicit_browser_session(action: str | None) -> bool:
    # No browser action should silently bind to a subscribed/user tab.  The AI's
    # control session is separate from viewport subscription state, and callers
    # must open/start or pass an explicit session_id/viewport_id before control,
    # snapshot, extract, or screenshot actions run.
    return False


def _merge_request_text_field(current: str | None, request: dict[str, Any] | None, key: str) -> str | None:
    from_request = _request_text_field(request, key)
    if current is not None and from_request is not None and str(current).strip() != from_request:
        raise ValueError(f"Conflicting browser request field '{key}'")
    return current if current is not None else from_request


def _resolve_browser_target_aliases_from_request(
    *,
    request: dict[str, Any] | None,
    session_id: str | None,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    session_id = _merge_request_text_field(session_id, request, "session_id")
    browser_session_id = _merge_request_text_field(browser_session_id, request, "browser_session_id")
    viewport_id = _merge_request_text_field(viewport_id, request, "viewport_id")
    surface_session_id = _merge_request_text_field(surface_session_id, request, "surface_session_id")
    if (
        session_id is not None
        and browser_session_id is not None
        and canonical_browser_runtime_alias(session_id) != canonical_browser_runtime_alias(browser_session_id)
    ):
        # ``vp-1``, ``browser:vp-1`` and ``surface:browser:vp-1`` name one runtime;
        # only a genuine target disagreement is a conflict.
        raise ValueError("Conflicting browser request fields 'session_id' and 'browser_session_id'")
    if browser_session_id is None and session_id is not None:
        browser_session_id = session_id
    return session_id, viewport_id, browser_session_id, surface_session_id


_URL_FIXUP_ACTIONS = frozenset({"open", "navigate", "tab_new"})


def _apply_browser_public_url_fixup(call_scope: dict[str, Any]) -> dict[str, Any] | None:
    """Repair scheme-less URLs on the actions that navigate, and report what changed."""

    action = str(call_scope.get("action") or "").strip()
    raw_steps = call_scope.get("steps")
    applied: dict[str, Any] = {}
    changes: list[dict[str, str]] = []
    if action in _URL_FIXUP_ACTIONS:
        fixed = fixup_public_navigation_url(call_scope.get("url"))
        if fixed is not None:
            applied["url"] = fixed
            changes.append({"input": str(call_scope.get("url")), "url": fixed})
    if isinstance(raw_steps, list):
        next_steps: list[Any] = []
        step_changed = False
        for step in raw_steps:
            if not isinstance(step, dict) or str(step.get("action") or step.get("kind") or "").strip() not in _URL_FIXUP_ACTIONS:
                next_steps.append(step)
                continue
            fixed = fixup_public_navigation_url(step.get("url"))
            if fixed is None:
                next_steps.append(step)
                continue
            step_changed = True
            changes.append({"input": str(step.get("url")), "url": fixed})
            next_steps.append({**step, "url": fixed})
        if step_changed:
            applied["steps"] = next_steps
    if not applied:
        return None
    applied["changes"] = changes
    return applied


def _capture_browser_public_command_args(call_scope: dict[str, Any]) -> dict[str, Any]:
    """Snapshot the public call exactly once, before any local normalization.

    This is the payload the exact-owner hop replays. Capturing it at entry keeps the
    owner running the same public command the caller issued, instead of a partially
    normalized derivative that would have to be re-derived on the far side.
    """

    captured: dict[str, Any] = {}
    for name in BROWSER_COMMAND_ARG_NAMES:
        value = call_scope.get(name)
        if value is not None:
            captured[name] = value
    adaptive = call_scope.get("kwargs")
    if isinstance(adaptive, dict):
        for name, value in _merge_adaptive_kwargs(adaptive).items():
            if value is not None and name not in captured:
                captured[name] = value
    return captured


def _browser_command_lane_args(
    *,
    normalized_action: str,
    session_id: str | None,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
    browser_action_id: str | None,
    runtime: str | None,
    runtime_mode: str | None,
    profile: str | None,
    isolated_profile: str | None,
    cdp_url: str | None,
    headed: bool,
    use_cloud: bool,
    stealth: dict[str, Any] | None,
    recording: dict[str, Any] | None,
) -> dict[str, Any]:
    """Project the lane-relevant, already-normalized command shape.

    Alias conflicts have already raised by this point, so every explicit target
    alias here refers to one runtime and converges onto one canonical lane. The
    launch fields are carried because an implicit isolated open is admitted on the
    viewport manager's own creation identity, which includes the Browser-Use
    launch/reuse signature.
    """

    return {
        "action": normalized_action,
        "session_id": session_id,
        "viewport_id": viewport_id,
        "browser_session_id": browser_session_id,
        "surface_session_id": surface_session_id,
        "browser_action_id": browser_action_id,
        "runtime": runtime,
        "runtime_mode": runtime_mode,
        "profile": profile,
        "isolated_profile": isolated_profile,
        "cdp_url": cdp_url,
        "headed": headed,
        "use_cloud": use_cloud,
        "stealth": stealth,
        "recording": recording,
    }


async def _run_browser_command_on_exact_owner(
    *,
    owner_route: Any,
    command_args: dict[str, Any],
    context: dict[str, Any] | None,
    scope: Any,
    browser_connector_config: Any,
    public_action: str | None,
    normalized_action: str,
    upload_sources: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Hand one whole public browser command to its exact viewport owner.

    The owner replays this same public entrypoint locally, so response shaping,
    evidence, the background operation registry and terminal wake attribution are
    produced once, by the process that owns the runtime.
    """

    from kait_os_main.services.browser.login_control import local_browser_login_slot

    try:
        envelope = build_browser_command_envelope(
            command_args=command_args,
            context=context,
            scope=scope,
            config=browser_connector_config,
            upload_sources=upload_sources,
            login_slot=local_browser_login_slot(scope) if normalized_action in {"open", "start"} else None,
        )
    except BrowserCommandEnvelopeError as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code=error.error_code,
        )
    try:
        return await execute_browser_command_on_owner(
            route=owner_route,
            envelope=envelope,
        )
    except BrowserCommandOwnerError as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code=error.error_code,
            extra={
                "owner_runtime_instance_id": getattr(owner_route, "runtime_instance_id", None),
                **({"detail": error.detail} if error.detail else {}),
            },
        )


def _normalize_browser_open_runtime_selector(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized or normalized == "visible":
        return None
    if normalized == "isolated":
        return "ephemeral"
    if normalized == "user_chrome":
        return "user_chrome"
    raise ValueError("browser.open runtime must be 'visible', 'isolated' or 'user_chrome'")


async def browser(
    action: str,
    session_id: str | None = None,
    browser_action_id: str | None = None,
    viewport_id: str | None = None,
    browser_session_id: str | None = None,
    surface_session_id: str | None = None,
    url: str | None = None,
    ref: str | None = None,
    target: dict[str, Any] | None = None,
    format: str | None = None,
    interactive: bool = False,
    compact: bool = True,
    depth: int = 6,
    max_chars: int | None = None,
    refs_mode: str | None = None,
    request: dict[str, Any] | None = None,
    steps: list[dict[str, Any]] | None = None,
    kind: str | None = None,
    limit: int | None = None,
    x: int | None = None,
    y: int | None = None,
    coordinate_space: str | None = None,
    basis_frame_id: str | None = None,

    view: str | None = None,
    columns: int | None = None,
    tile_height: int | None = None,
    max_tiles: int | None = None,
    max_height: int | None = None,
    button: str | None = None,
    text: str | None = None,
    key: str | None = None,
    value: Any | None = None,
    mode: str | None = None,
    preset: str | None = None,
    width: int | None = None,
    height: int | None = None,
    storage_key: str | None = None,
    tab: int | str | None = None,
    target_id: str | None = None,
    values: list[str] | None = None,
    sources: list[str] | None = None,
    fields: list[dict[str, Any]] | None = None,
    modifiers: list[str] | None = None,
    delta_x: int | None = None,
    delta_y: int | None = None,
    time_ms: int | None = None,
    selector: str | None = None,
    text_gone: str | None = None,
    timeout_ms: int | None = None,
    fn: str | None = None,
    script: str | None = None,
    repeat: int | None = None,
    hold_ms: int | None = None,
    include_screenshot: bool = False,
    options: dict[str, Any] | None = None,
    action_params: dict[str, Any] | None = None,
    runtime: str | None = None,
    browser: str | None = None,
    runtime_mode: str | None = None,
    cdp_url: str | None = None,
    profile: str | None = None,
    isolated_profile: str | None = None,
    headed: bool | None = None,
    use_cloud: bool = False,
    cloud_timeout: int | None = None,
    cloud_proxy_country_code: str | None = None,
    cloud_profile_id: str | None = None,
    stealth: dict[str, Any] | None = None,
    recording: dict[str, Any] | None = None,
    command: str | None = None,
    command_params: dict[str, Any] | None = None,
    owner_profile_id: str | None = None,
    owner_id: str | None = None,
    bound_ai_id: str | None = None,
    allow_script_execution: bool = False,
    require_visible_attachment: bool = False,
    allow_implicit_session: bool = False,
    include_scope_diagnostics: bool = False,
    include_full_url: bool = False,
    max_url_chars: int | None = None,
    include_pre_action_verification: bool = False,
    response_mode: str | None = "compact",
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """OpenClaw-aligned browser tool shell with `action` dispatch."""

    if isinstance(action, str) and action.strip().lower() == "request_otp":
        # Protected Owner authentication is never forwarded through the browser
        # command lane, a detached runtime, or the generic Studio bridge.
        # Leave out of the public schema until exact parked-wait + Desktop
        # private delivery are available at the same process/owner boundary.
        return _request_otp(locals())

    # A bare host is what a person types into an address bar. Repairing it here,
    # before the call is captured, means the exact-owner hop replays the repaired
    # command and the navigation guard still sees a real absolute URL.
    url_fixup = _apply_browser_public_url_fixup(locals())
    url = url_fixup["url"] if url_fixup else url
    steps = url_fixup["steps"] if url_fixup and "steps" in url_fixup else steps
    public_command_args = _capture_browser_public_command_args(locals())
    public_action = _direct_browser_public_action_name(action)
    try:
        validate_public_browser_feature_call(str(action or ""), locals())
    except ValueError as error:
        return _browser_error_response(action=str(action), error=error, error_code="browser_invalid_request")
    session_id = _coerce_browser_text_identifier(session_id)
    viewport_id = _coerce_browser_text_identifier(viewport_id)
    browser_session_id = _coerce_browser_text_identifier(browser_session_id)
    surface_session_id = _coerce_browser_text_identifier(surface_session_id)

    try:
        browser_action_id = _coerce_browser_text_identifier(browser_action_id)
        browser_action_id = _merge_request_text_field(browser_action_id, request, "browser_action_id")
        if browser_action_id is not None:
            request = {**(request or {}), "browser_action_id": browser_action_id}
        session_id, viewport_id, browser_session_id, surface_session_id = _resolve_browser_target_aliases_from_request(
            request=request,
            session_id=session_id,
            viewport_id=viewport_id,
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
        )
        # The command lane is chosen from the first explicit alias, so aliases that
        # name different runtimes must fail here rather than queue on one runtime
        # while the dispatcher drives another.
        assert_browser_command_target_aliases_converge(
            session_id=session_id,
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
            viewport_id=viewport_id,
        )
    except ValueError as error:
        return _browser_error_response(
            action=public_action or str(action or "unknown").strip().lower() or "unknown",
            error=error,
            error_code="browser_invalid_request",
        )
    kind = _coerce_browser_kind_from_model_shape(action, kind)
    action = _coerce_browser_action_from_model_shape(
        action,
        kind,
        url,
        session_id=session_id,
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
    )
    resolved_action_params = action_params
    resolved_command_params = command_params
    normalized_action = str(action or "").strip().lower()
    try:
        selected_public_runtime_mode = _normalize_browser_open_runtime_selector(runtime) if normalized_action == "open" else None
        if selected_public_runtime_mode is not None:
            if runtime_mode is not None and str(runtime_mode).strip() != selected_public_runtime_mode:
                raise ValueError("Conflicting browser runtime selectors: use public runtime or internal runtime_mode, not both")
            runtime_mode = selected_public_runtime_mode

            # Public isolated sessions should remain observable by default. Internal
            # automation that intentionally runs in the background must opt out with
            # headed=False (for example, UI App capture).
            if headed is None:
                headed = True
        # Which of the owner's paired browsers runtime='user_chrome' uses: never a new runtime value.
        from kait_os_main.services.browser.user_chrome_relay.browsers import normalize_user_browser_family

        user_browser = normalize_user_browser_family(browser)
        if user_browser is not None and (normalized_action != "open" or runtime_mode != "user_chrome"):
            raise ValueError("browser applies only to browser.open(runtime='user_chrome')")
    except ValueError as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code="browser_invalid_request",
        )
    normalized_response_mode = str(response_mode or "compact").strip().lower()
    response_payload_compact = normalized_response_mode != "full"
    dispatcher_compact = compact if normalized_action == "snapshot" else (compact and response_payload_compact)
    normalized_kwargs = _merge_adaptive_kwargs(kwargs)
    raw_params = normalized_kwargs.get("params")
    unknown_action_params = {key: value for key, value in normalized_kwargs.items() if key != "params"}
    if normalized_action != "command":
        merged_action_params: dict[str, Any] = {}
        if isinstance(resolved_action_params, dict):
            merged_action_params.update(resolved_action_params)
        if isinstance(raw_params, dict):
            merged_action_params.update(raw_params)
        merged_action_params.update(unknown_action_params)
        if coordinate_space is not None and "coordinate_space" not in merged_action_params and "coordinateSpace" not in merged_action_params:
            merged_action_params["coordinate_space"] = coordinate_space
        if basis_frame_id is not None and "basis_frame_id" not in merged_action_params and "basisFrameId" not in merged_action_params:
            merged_action_params["basis_frame_id"] = basis_frame_id

        if normalized_action in {"network", "act"}:
            for raw_key, raw_value in (("limit", limit), ("max_chars", max_chars)):
                if raw_value is not None:
                    merged_action_params.setdefault(raw_key, raw_value)
        if normalized_action == "overview":
            for raw_key, raw_value in (
                ("view", view),
                ("columns", columns),
                ("tile_height", tile_height),
                ("max_tiles", max_tiles),
                ("max_height", max_height),
            ):
                if raw_value is not None and raw_key not in merged_action_params:
                    merged_action_params[raw_key] = raw_value
        if storage_key is not None and "storage_key" not in merged_action_params:
            merged_action_params["storage_key"] = storage_key
        if normalized_action == "act" and str(kind or "").strip().lower() in {"resize", "emulate"}:
            for raw_key, raw_value in (("width", width), ("height", height), ("mode", mode), ("preset", preset)):
                if raw_value is not None and raw_key not in merged_action_params:
                    merged_action_params[raw_key] = raw_value
        if normalized_action == "act" and str(kind or "").strip().lower() == "upload" and sources is not None and "sources" not in merged_action_params:
            merged_action_params["sources"] = sources
        if tab is not None and "tab" not in merged_action_params:
            merged_action_params["tab"] = tab
        if target_id is not None and "target_id" not in merged_action_params and "targetId" not in merged_action_params:
            merged_action_params["target_id"] = target_id
        if normalized_action == "storage" and value is not None and "value" not in merged_action_params:
            merged_action_params["value"] = value
        if normalized_action == "sequence":
            merged_action_params["timeout_ms"] = timeout_ms if timeout_ms is not None else 120000
            # The existing owner budget resolver reads top-level timeout_ms.
            public_command_args["timeout_ms"] = merged_action_params["timeout_ms"]
        if steps is not None and "steps" not in merged_action_params:
            merged_action_params["steps"] = steps
        if isinstance(options, dict) and "options" not in merged_action_params:
            merged_action_params["options"] = options
        resolved_action_params = merged_action_params or None
    if resolved_command_params is None and normalized_action == "command" and isinstance(raw_params, dict):
        resolved_command_params = raw_params
    try:
        feature_kind = str(kind or "") if normalized_action == "act" else normalized_action
        validate_browser_feature_params(feature_kind, resolved_action_params or {})
        if public_action in {"tab_select", "tab_close"}:
            if not target_id or (resolved_action_params or {}).get("target_generation") is None:
                raise ValueError("tab_select/tab_close require target_id and target_generation from tabs")
        if normalized_action == "extract" and limit is not None and str(kind or "") not in BROWSER_EXTRACT_LIMIT_KINDS:
            raise ValueError(
                "extract limit counts items and applies to "
                f"{', '.join(sorted(BROWSER_EXTRACT_LIMIT_KINDS))}; use max_chars for text size"
            )
        if normalized_action == "record" and kind not in {None, "trace", "video", "gif"}:
            raise ValueError("record kind must be trace, video or gif")
        if normalized_action == "network" and kind in {"list", "response_body"}:
            network_params = resolved_action_params or {}
            forbidden = {"request_id", "offset", "max_chars"} if kind == "list" else {"cursor", "limit", "contains", "errors_only"}
            if forbidden.intersection(network_params):
                raise ValueError("network list uses cursor/limit/contains/errors_only; response_body uses request_id/offset/max_chars")
        if normalized_action == "network" and kind == "response_body" and not (resolved_action_params or {}).get("request_id"):
            raise ValueError("network response_body requires request_id")
        if normalized_action == "overview":
            resolved_action_params = resolve_browser_overview_params(resolved_action_params)
    except BrowserLimitValidationError as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code="browser_validation_failed",
            extra={"error_detail": error.to_detail()},
        )
    except ValueError as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error, error_code="browser_invalid_request",
        )
    scope = resolve_browser_tool_scope(
        context=_context,
        owner_profile_id=owner_profile_id,
        owner_id=owner_id,
        bound_ai_id=bound_ai_id,
    )
    normalized_action = str(action or "").strip().lower()
    try:
        browser_connector_config = await load_browser_config(_context)
    except Exception as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=RuntimeError("Browser connector configuration is unavailable."),
            error_code="browser_connector_config_unavailable",
            extra={"reason": type(error).__name__},
        )
    if not bool(getattr(browser_connector_config, "enabled", False)):
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=PermissionError("Browser connector is disabled."),
            error_code="browser_connector_disabled",
        )

    # A command whose own inner deadline cannot fit the whole-command budget could
    # never return a structured terminal result - the transport would expire first.
    # Reject it here, before the owner hop and before any lane/dispatcher work, so it
    # stays an actionable public validation failure and starts zero side effects.
    command_budget_violation = resolve_browser_command_budget_violation(public_command_args)
    if command_budget_violation is not None:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=ValueError(
                "Requested browser timeout exceeds the bounded whole-command budget "
                f"({command_budget_violation['requested_inner_timeout_ms']}ms requested, "
                f"{command_budget_violation['allowed_inner_timeout_ms']}ms allowed)."
            ),
            error_code="browser_command_budget_exceeded",
            extra={
                "error_detail": command_budget_violation,
                "recovery": {
                    "safe_retry": True,
                    "hint": (
                        "Lower timeout_ms to at most "
                        f"{command_budget_violation['allowed_inner_timeout_ms']}ms, or run the "
                        "work as a background action, and retry."
                    ),
                },
            },
        )

    # Upload reads must be admitted under the original caller context before the
    # signed owner hop drops worker/mount restrictions. Reuse request normalization
    # so legacy sources/text/values/files take exactly the dispatch path. The owner
    # checks the signed exact-file admission; no directory policy crosses the hop.
    admitted_local_sources: list[str] = []
    from kait_os_main.services.browser.form_controls import BrowserUploadAdmission, is_remote_upload_source

    request_kind = request.get("kind") if isinstance(request, dict) else None
    if normalized_action == "act" and str(request_kind or kind or "").strip().lower() == "upload":
        if not any((session_id, browser_session_id, surface_session_id, viewport_id)):
            return _browser_error_response(
                action=public_action or normalized_action,
                error=ValueError("Upload requires an explicit browser session_id."),
                error_code="browser_session_required",
            )
        try:
            from .dispatcher import build_browser_action_request
            from kait_os_main.services.browser.form_controls import admit_upload_sources

            upload_request = build_browser_action_request(
                request=request, kind=kind, ref=ref, target=target, url=url,
                x=x, y=y, coordinate_space=coordinate_space, basis_frame_id=basis_frame_id,
                button=button, text=text, key=key, value=value, values=values,
                fields=fields, modifiers=modifiers, delta_x=delta_x, delta_y=delta_y,
                time_ms=time_ms, selector=selector, text_gone=text_gone,
                timeout_ms=timeout_ms, fn=fn, script=script, repeat=repeat,
                hold_ms=hold_ms, params=resolved_action_params,
                include_screenshot=include_screenshot,
            )
            admitted_sources = await admit_upload_sources(upload_request.sources, context=_context)
            admitted_local_sources.extend(source for source in admitted_sources if not is_remote_upload_source(source))
            request = {**upload_request.to_dict(), "sources": list(admitted_sources)}
            # Consume only canonical paths, both locally and across the owner hop.
            public_command_args["request"] = request
        except Exception as error:
            return _browser_error_response(
                action=public_action or normalized_action,
                error=error,
                error_code="browser_upload_source_denied",
            )

    if normalized_action == "sequence":
        if not any((session_id, browser_session_id, surface_session_id, viewport_id)):
            return _browser_error_response(
                action="sequence", error=ValueError("Sequence requires an explicit session_id."),
                error_code="browser_session_required",
            )
        try:
            from .dispatcher import prepare_browser_action_sequence

            prepared_steps = prepare_browser_action_sequence(request=request, params=resolved_action_params)
        except (ValueError, TypeError) as error:
            return _browser_error_response(action="sequence", error=error, error_code="browser_invalid_request")
        try:
            from kait_os_main.services.browser.form_controls import admit_upload_sources

            normalized_steps = []
            for raw_step, step_payload, step_request in prepared_steps:
                if step_request is not None and step_request.kind.value == "upload":
                    admitted = await admit_upload_sources(step_request.sources, context=_context)
                    admitted_local_sources.extend(source for source in admitted if not is_remote_upload_source(source))
                    step_payload = {**step_request.to_dict(), "sources": list(admitted)}
                    for meta_key in ("id", "label", "name"):
                        if raw_step.get(meta_key) is not None:
                            step_payload[meta_key] = raw_step[meta_key]
                normalized_steps.append(step_payload)
            request = {**(request or {}), "steps": normalized_steps}
            public_command_args["request"] = request
        except Exception as error:
            return _browser_error_response(action="sequence", error=error, error_code="browser_upload_source_denied")
    # Serialization and execution both belong to the process that owns the physical
    # runtime. The connector policy was resolved just above under the caller's real
    # request/DB context, so it crosses the hop as a plain snapshot instead of being
    # re-derived (and possibly widened) from owner process defaults.
    owner_route = None if is_browser_command_owner_local(_context) else resolve_browser_command_owner_route()
    if owner_route is not None:
        return await _run_browser_command_on_exact_owner(
            owner_route=owner_route,
            command_args=public_command_args,
            context=_context,
            scope=scope,
            browser_connector_config=browser_connector_config,
            public_action=public_action,
            normalized_action=normalized_action,
            upload_sources=tuple(dict.fromkeys(admitted_local_sources)),
        )

    allow_file_url_navigation = bool(getattr(browser_connector_config, "allow_file_url_navigation", True))
    allow_same_user_session_sharing = bool(
        getattr(browser_connector_config, "allow_same_user_session_sharing", True)
    )
    service = BrowserAuthorityService(
        allow_same_user_session_sharing=allow_same_user_session_sharing,
        **({
            "upload_admission": BrowserUploadAdmission(str(scope.user_id or ""), tuple(admitted_local_sources)),
            "upload_browser_config": browser_connector_config,
        } if admitted_local_sources else {}),
    )

    # One public command is one FIFO ticket on the exact runtime's lane. Nothing
    # DB-backed is held while queueing: the connector policy and the authority
    # service are already resolved, and the ticket is taken immediately before the
    # dispatcher's atomic causal range (discover/create/wait/navigate/observe/close).
    command_lane_args = _browser_command_lane_args(
        normalized_action=normalized_action,
        session_id=session_id,
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
        browser_action_id=browser_action_id,
        runtime=runtime,
        runtime_mode=runtime_mode,
        profile=profile,
        isolated_profile=isolated_profile,
        cdp_url=cdp_url,
        headed=bool(headed),
        use_cloud=use_cloud,
        stealth=stealth,
        recording=recording,
    )
    # A ``viewport_id``-only target is raw surface identity. Resolve it against the
    # owner-local authority (read-only, exact scope, no same-user sharing) so a valid
    # isolated runtime keeps its own lane and independent runtimes stay parallel;
    # an unresolvable id falls back to the conservative visible barrier.
    resolved_viewport_runtime_id = None
    if command_targets_viewport_alias_only(command_lane_args) is not None:
        resolved_viewport_runtime_id = await resolve_viewport_alias_runtime_id(
            service,
            scope=scope,
            viewport_id=viewport_id,
        )
    command_lane_identity = resolve_browser_command_lane(
        command_lane_args,
        _context,
        scope=scope,
        resolved_viewport_runtime_id=resolved_viewport_runtime_id,
    )
    # The queue deadline is derived from the same transport budget the caller used,
    # so a command that never gets admitted answers with a structured queued failure
    # before the caller's socket deadline can fire.
    command_queue_deadline_seconds = resolve_browser_command_queue_deadline_seconds(
        public_command_args
    )
    try:
        async with browser_command_lane(
            command_lane_identity,
            queue_deadline_seconds=command_queue_deadline_seconds,
        ):
            response = await dispatch_browser_tool_action(
                service=service,
                action=action,
                scope=scope,
                context=_context,
                viewport_id=viewport_id,
                browser_session_id=browser_session_id,
                surface_session_id=surface_session_id,
                url=url,
                ref=ref,
                target=target,
                request=request,
                kind=kind,
                limit=limit,
                x=x,
                y=y,
                coordinate_space=coordinate_space,
                basis_frame_id=basis_frame_id,
                button=button,
                text=text,
                key=key,
                value=value,
                values=values,
                fields=fields,
                modifiers=modifiers,
                delta_x=delta_x,
                delta_y=delta_y,
                time_ms=time_ms,
                selector=selector,
                text_gone=text_gone,
                timeout_ms=timeout_ms,
                fn=fn,
                script=script,
                repeat=repeat,
                hold_ms=hold_ms,
                params=resolved_action_params,
                include_screenshot=include_screenshot,
                allow_script_execution=allow_script_execution,
                require_visible_attachment=require_visible_attachment,
                allow_file_url_navigation=allow_file_url_navigation,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
                include_scope_diagnostics=include_scope_diagnostics,
                snapshot_format=format,
                interactive=interactive,
                compact=dispatcher_compact,
                depth=depth,
                max_chars=max_chars,
                refs_mode=refs_mode,
                runtime_mode=runtime_mode,

                cdp_url=cdp_url,
                profile=profile,
                isolated_profile=isolated_profile,
                headed=bool(headed),
                use_cloud=use_cloud,
                cloud_timeout=cloud_timeout,
                cloud_proxy_country_code=cloud_proxy_country_code,
                cloud_profile_id=cloud_profile_id,
                stealth=stealth,
                recording=recording,
                command=command,
                command_params=resolved_command_params,
                allow_implicit_session=allow_implicit_session or _allows_safe_implicit_browser_session(action),
                user_browser=user_browser,
            )
        finalized = _finalize_browser_response_preserving_diagnostics(
            response,
            include_full_url=include_full_url,
            max_url_chars=max_url_chars,
            include_pre_action_verification=include_pre_action_verification,
            response_mode=response_mode,
        )
        if url_fixup is not None and isinstance(finalized, dict):
            finalized["url_fixup"] = list(url_fixup["changes"])
        return _restore_direct_browser_public_action(finalized, public_action=public_action)
    except httpx.TimeoutException as error:
        # A missing HTTP reply is not proof the owner did nothing. In particular,
        # do not retry mutation or advise reconnect merely from an empty ReadTimeout.
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=RuntimeError("Browser owner transport timed out; execution outcome is unconfirmed."),
            error_code="browser_transport_timeout",
            extra={
                "phase": "owner_transport", "transport_error_type": type(error).__name__,
                "effect_status": "unknown", "side_effect_started": None,
                "recovery": {"safe_retry": False, "next_action": "observe_state_before_retry"},
            },
        )
    except BrowserCommandQueueRejected as error:
        # Refused while queueing: zero browser side effects started, so this is a
        # normal structured public failure rather than a transport error.
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code=error.error_code,
            extra=error.to_payload(),
        )
    except BrowserNavigationGuardViolation as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code=error.error_code,
            extra={
                **error.to_payload(),
                **({"url_fixup": list(url_fixup["changes"])} if url_fixup is not None else {}),
            },
        )
    except BrowserTargetUnavailableError as error:
        # The tab went away under the runtime; retrying is safe because nothing ran.
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code=error.error_code,
            extra=dict(error.payload or {}),
        )
    except PermissionError as error:
        return _browser_error_response(action=public_action or normalized_action or "unknown", error=error, error_code="browser_policy_denied")
    except LookupError as error:
        if getattr(error, "error_code", None) == "browser_scope_mismatch":
            diagnostics = await _collect_browser_scope_diagnostics(
                service=service,
                scope=scope,
                viewport_id=viewport_id,
                browser_session_id=browser_session_id,
                surface_session_id=surface_session_id,
            )
            to_payload = getattr(error, "to_browser_error_payload", None)
            payload = (
                to_payload(action=normalized_action or "unknown")
                if callable(to_payload)
                else _browser_error_response(
                    action=normalized_action or "unknown",
                    error=error,
                    error_code="browser_scope_mismatch",
                )
            )
            extra = _browser_scope_diagnostic_extra(
                diagnostics,
                include_scope_diagnostics=include_scope_diagnostics,
            )
            if extra:
                payload.update(extra)
            finalized = response_compaction.finalize_browser_tool_response(
                payload,
                include_full_url=include_full_url,
                max_url_chars=max_url_chars,
                include_pre_action_verification=include_pre_action_verification,
                response_mode=response_mode,
            )
            return _restore_direct_browser_public_action(finalized, public_action=public_action)
        to_payload = getattr(error, "to_browser_error_payload", None)
        if callable(to_payload):
            payload = to_payload(action=normalized_action or "unknown")
            finalized = response_compaction.finalize_browser_tool_response(
                payload,
                include_full_url=include_full_url,
                max_url_chars=max_url_chars,
                include_pre_action_verification=include_pre_action_verification,
                response_mode=response_mode,
            )
            return _restore_direct_browser_public_action(finalized, public_action=public_action)
        if isinstance(error, KeyError):
            return _browser_error_response(
                action=public_action or normalized_action or "unknown",
                error=error,
                error_code="browser_invalid_request",
            )
        invalid_ref_extra = _browser_invalid_ref_recovery(error)
        if invalid_ref_extra is not None:
            return _browser_error_response(
                action=public_action or normalized_action or "unknown",
                error=error,
                error_code="browser_invalid_ref",
                extra=invalid_ref_extra,
            )
        diagnostics = await _collect_browser_scope_diagnostics(
            service=service,
            scope=scope,
            viewport_id=viewport_id,
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
        )
        extra = _browser_scope_diagnostic_extra(
            diagnostics,
            include_scope_diagnostics=include_scope_diagnostics,
        )
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code="browser_not_found",
            extra=extra,
        )
    except NotImplementedError as error:
        return _browser_error_response(action=public_action or normalized_action or "unknown", error=error, error_code="browser_not_supported")
    except BrowserLimitValidationError as error:
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code="browser_validation_failed",
            extra={"error_detail": error.to_detail()},
        )
    except ValueError as error:
        if _is_browser_session_required_error(error):
            extra: dict[str, Any] = _browser_session_required_recovery()
            if include_scope_diagnostics:
                diagnostics = await _collect_browser_scope_diagnostics(
                    service=service,
                    scope=scope,
                    viewport_id=viewport_id,
                    browser_session_id=browser_session_id,
                    surface_session_id=surface_session_id,
                )
                diagnostic_extra = _browser_scope_diagnostic_extra(
                    diagnostics,
                    include_scope_diagnostics=include_scope_diagnostics,
                )
                if diagnostic_extra:
                    extra.update(diagnostic_extra)
            return _browser_error_response(
                action=public_action or normalized_action or "unknown",
                error=ValueError("No active browser session was found for this action."),
                error_code="browser_session_required",
                extra=extra,
            )
        return _browser_error_response(action=public_action or normalized_action or "unknown", error=error, error_code="browser_invalid_request")
    except RuntimeError as error:
        # A runtime failure that already knows what happened (a held JavaScript dialog, a
        # tab the browser is not drawing) keeps its own code and recovery instead of being
        # flattened into a bare message.
        structured: dict[str, Any] = {}
        error_payload = getattr(error, "payload", None)
        if isinstance(error_payload, dict):
            structured.update(error_payload)
        for field in ("recovery", "side_effect_started", "visibility_state", "input_latency_ms"):
            value = getattr(error, field, None)
            if value is not None and field not in structured:
                structured[field] = value
        return _browser_error_response(
            action=public_action or normalized_action or "unknown",
            error=error,
            error_code=str(getattr(error, "error_code", None) or "browser_runtime_error"),
            extra=structured or None,
        )


# Match the handler's Python defaults, including values the tool wrapper supplies.
# target_generation is a flat adaptive argument; no aliases or nested arguments.
_OTP_TOOL_DEFAULTS = {
    name: param.default for name, param in signature(browser).parameters.items()
    if name not in {"action", "session_id", "target_id", "_context", "kwargs"}
    and param.default is not Parameter.empty
}


def _request_otp(args: dict[str, Any]) -> dict[str, Any]:
    adaptive = args["kwargs"]
    generation = adaptive.get("target_generation")
    exact_ids = (args["session_id"], args["target_id"])
    if (
        args["action"] != "request_otp"
        or adaptive.keys() != {"target_generation"}
        or type(generation) is not int or not 1 <= generation <= 2**53 - 1
        or not all(type(value) is str and 0 < len(value) <= 160 and value == value.strip() for value in exact_ids)
        or any(type(args[name]) is not type(default) or args[name] != default for name, default in _OTP_TOOL_DEFAULTS.items())
    ):
        return _browser_error_response(
            action="request_otp", error=ValueError("Exact session_id, target_id and target_generation only; never supply a code."),
            error_code="browser_invalid_request",
        )
    return _browser_error_response(
        action="request_otp", error=RuntimeError("Protected Owner OTP is unavailable. Complete the step on the original site."),
        error_code="browser_owner_otp_unavailable", extra={"retryable": False},
    )