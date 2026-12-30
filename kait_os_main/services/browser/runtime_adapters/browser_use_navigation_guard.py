"""Browser-Use navigation interception and paused-request processing.

Navigation/DNS policy stays in the canonical navigation_guard module. The
adapter exposes five narrow lazy capabilities, owns the actual session and
keeps action preflight/target admission/final-URL validation outside this owner.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol, cast

from kait_os_main.contracts.browser import BrowserPolicyContract
from kait_os_main.services.browser.navigation_guard import (
    BrowserDestinationScope,
    BrowserNavigationGuardViolation,
    BrowserNavigationRouteDecision,
    assert_browser_navigation_allowed,
    browser_destination_scope_for_explicit_request,
    browser_destination_scope_from_recorded,
    evaluate_browser_navigation_route_request,
    record_browser_destination_scope,
    resolve_browser_navigation_addresses,
)
from kait_os_main.utils.text_coercion import coerce_optional_text


class _FetchCommands(Protocol):
    enable: Callable[..., Awaitable[object]]
    disable: Callable[..., Awaitable[object]]
    continueRequest: Callable[..., object]  # noqa: N815 - CDP method name
    failRequest: Callable[..., object]  # noqa: N815 - CDP method name


class _CDPCommands(Protocol):
    Fetch: _FetchCommands


class NavigationCDPClient(Protocol):
    send: _CDPCommands


class NavigationCDPSession(Protocol):
    cdp_client: NavigationCDPClient
    session_id: str | None


class _ModelDumpEvent(Protocol):
    def model_dump(self) -> dict[str, object]: ...


@dataclass(frozen=True)
class NavigationGuardRuntimePorts:
    supports_direct_cdp: Callable[[], bool]
    read_state: Callable[[], dict[str, object]]
    write_state: Callable[[dict[str, object]], None]
    target_cdp_session: Callable[[str | None], Awaitable[NavigationCDPSession]]
    focused_cdp_session: Callable[[], Awaitable[NavigationCDPSession]]


logger = logging.getLogger(f"{__package__}.browser_use")


_GUARDS = 'navigation_guards_by_cdp_session'
# Local destinations this session asked for explicitly. A history entry is a
# destination the caller requested earlier, so entering it again is not a new
# grant; only anchors recorded here may be re-armed by history_scope_for.
_REMEMBERED_LOCAL_ANCHORS = 'explicit_local_anchors'
_MAX_REMEMBERED_LOCAL_ANCHORS = 8


def _guard_for_connection(state: dict[str, object], session_id: str | None) -> dict:
    guards = state.get(_GUARDS)
    if isinstance(guards, dict):
        guard = guards.get(session_id) if session_id else None
    else:
        guard = state.get('navigation_route_guard')
    if not isinstance(guard, dict) or guard.get('session_id') != session_id or not session_id:
        return {}
    if guard.get('installed') is not True or guard.get('callback_registered') is not True:
        return {}
    return guard


def _publish_guard(runtime: NavigationGuardRuntimePorts, guard: dict, *, select: bool = True) -> None:
    # Fetch.enable, DNS and Page actions can suspend while a sibling installs a
    # hook. Only replace our own slot, never restore stale surrounding state.
    state = runtime.read_state()
    previous = state.get(_GUARDS)
    guards = dict(previous) if isinstance(previous, dict) else {}
    sid = guard.get('session_id')
    current = state.get('navigation_route_guard')
    if sid:
        guards = {key: row for key, row in guards.items() if isinstance(row, dict)
                  and row.get('target_id') != guard.get('target_id') and key != sid}
        guards[sid] = guard
        state[_GUARDS] = dict(list(guards.items())[-64:])
    if select or (isinstance(current, dict) and current.get('session_id') == sid):
        state['navigation_route_guard'] = guard
    runtime.write_state(state)


def connection_scope(runtime: NavigationGuardRuntimePorts, session_id: str | None) -> BrowserDestinationScope:
    guard = _guard_for_connection(runtime.read_state(), session_id)
    return browser_destination_scope_from_recorded(guard.get('destination_scope'))


def narrow_for_document(runtime: NavigationGuardRuntimePorts, session_id: str | None, url: str | None) -> None:
    guard = _guard_for_connection(runtime.read_state(), session_id)
    scope = browser_destination_scope_from_recorded(guard.get('destination_scope'))
    if not scope.allows_local_targets or scope.allows_local_url(url):
        return
    public = browser_destination_scope_for_explicit_request(None, source='document_exit')
    _publish_guard(runtime, {**guard, 'destination_scope': public.to_payload(),
                             'allow_local_targets': False, 'allow_local_targets_source': public.source}, select=False)


def _remember_local_anchor(previous: object, scope: BrowserDestinationScope) -> list[dict[str, str]]:
    """Bounded record of the local anchors this session established explicitly."""
    anchors = [dict(entry) for entry in previous if isinstance(entry, dict)] if isinstance(previous, (list, tuple)) else []
    if not scope.allows_local_targets or not scope.anchor_url:
        return anchors[-_MAX_REMEMBERED_LOCAL_ANCHORS:]
    kept = [entry for entry in anchors if entry.get('anchor_url') != scope.anchor_url]
    return [scope.to_payload(), *kept][:_MAX_REMEMBERED_LOCAL_ANCHORS]


def history_scope_for(
    runtime: NavigationGuardRuntimePorts, session_id: str | None, url: str | None,
) -> BrowserDestinationScope | None:
    """The scope a history landing may re-enter, or None when it would widen reach."""
    guard = _guard_for_connection(runtime.read_state(), session_id)
    target = str(url or '').strip()
    if not target:
        return None
    for entry in guard.get(_REMEMBERED_LOCAL_ANCHORS) or ():
        anchor = browser_destination_scope_from_recorded(entry)
        if anchor.allows_local_url(target):
            return browser_destination_scope_for_explicit_request(target, source=anchor.source)
    return None


def rearm_history_scope(
    runtime: NavigationGuardRuntimePorts, session_id: str | None, scope: BrowserDestinationScope,
) -> None:
    """Publish the remembered scope so the request guard admits the history landing."""
    guard = _guard_for_connection(runtime.read_state(), session_id)
    if not guard:
        return
    _publish_guard(runtime, {**guard, 'destination_scope': record_browser_destination_scope(scope),
                             'allow_local_targets': scope.allows_local_targets,
                             'allow_local_targets_source': scope.source}, select=False)


async def install_navigation_route_guard(
    runtime: NavigationGuardRuntimePorts,
    policy: BrowserPolicyContract,
    *,
    requested_url: str | None = None,
    target_id: str | None = None,
) -> dict[str, object]:
    """Install internal CDP request interception guard for navigation SSRF preflight.

    This is intentionally not a public browser-tool action or knob.  Browser-Use
    exposes CDP event callbacks through its client register surface; this helper
    binds the existing navigation guard decision owner to Fetch.requestPaused so
    unsafe document/subframe navigation can be failed before it reaches the page.
    """

    if not runtime.supports_direct_cdp():
        return {"installed": False, "reason": "cdp_unavailable"}
    cdp_session = await runtime.target_cdp_session(target_id)
    cdp_client = cdp_session.cdp_client
    target_session_id = cdp_session.session_id
    actual_target = getattr(cdp_session, 'target_id', None)
    if not target_session_id or (target_id and actual_target != target_id):
        return {'installed': False, 'reason': 'cdp_target_mismatch'}
    guard_state = _guard_for_connection(runtime.read_state(), target_session_id)
    # The scope comes from the URL a caller explicitly asked for, never from what
    # the page reports about itself.  A page that redirects, rewrites its own URL
    # or pushes history entries cannot widen what this session may reach.
    destination_scope = browser_destination_scope_from_recorded(guard_state.get("destination_scope"))
    if requested_url is not None:
        # Derive the scope first, then validate the same URL under it.  The preflight
        # never grants local reach on its own; it only confirms the caller's target is
        # acceptable, and the derived scope is what the route callback enforces.
        destination_scope = browser_destination_scope_for_explicit_request(requested_url)
        try:
            assert_browser_navigation_allowed(
                requested_url, policy, allow_local_targets=destination_scope.allows_local_targets,
            )
        except BrowserNavigationGuardViolation:
            destination_scope = browser_destination_scope_for_explicit_request(None, source="rejected_request")
    allow_local_targets = destination_scope.allows_local_targets
    remembered_anchors = _remember_local_anchor(guard_state.get(_REMEMBERED_LOCAL_ANCHORS), destination_scope)
    # A target ID is not a live CDP binding. Re-arm on every explicit
    # navigation so a reconnect or a replaced callback cannot skip the fence.

    # CDP reads command replies on the same loop that dispatches this callback.
    # Keep each task until completion, but never wait for its reply in the hook.
    pending: set[asyncio.Task[dict[str, object]]] = set()

    def _on_request_done(task: asyncio.Task[dict[str, object]]) -> None:
        pending.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error("Browser navigation guard failed to handle Fetch.requestPaused", exc_info=error)

    def _on_request_paused(event: object, session_id: str | None = target_session_id) -> None:
        task = asyncio.create_task(
            handle_navigation_route_request_paused(
                runtime,
                event,
                policy,
                cdp_client=cdp_client,
                session_id=session_id,
            )
        )
        pending.add(task)
        task.add_done_callback(_on_request_done)

    await cdp_client.send.Fetch.enable(
        params={
            "patterns": [{"urlPattern": "*", "requestStage": "Request"}],
            "handleAuthRequests": False,
        },
        session_id=target_session_id,
    )
    register = getattr(cdp_client, "register", None)
    fetch_register = getattr(register, "Fetch", None) if register is not None else None
    request_paused_register = getattr(fetch_register, "requestPaused", None) if fetch_register is not None else None
    fetch_disable_error_type: str | None = None
    if callable(request_paused_register):
        request_paused_register(_on_request_paused)
        callback_registered = True
    else:
        callback_registered = False
        try:
            await cdp_client.send.Fetch.disable(params={}, session_id=target_session_id)
        except Exception as exc:
            fetch_disable_error_type = type(exc).__name__
            logger.warning(
                "Browser navigation guard callback was unavailable and Fetch cleanup failed",
                exc_info=True,
            )
    guard_state = {
        "installed": callback_registered,
        "method": "cdp_fetch_request_paused",
        "target_id": getattr(cdp_session, "target_id", None),
        "session_id": target_session_id,
        "callback_registered": callback_registered,
        "destination_scope": record_browser_destination_scope(destination_scope),
        "allow_local_targets": allow_local_targets,
        "allow_local_targets_source": destination_scope.source,
        _REMEMBERED_LOCAL_ANCHORS: remembered_anchors,
    }
    if not callback_registered:
        guard_state["reason"] = "callback_unavailable"
    if fetch_disable_error_type is not None:
        guard_state["fetch_disable_error_type"] = fetch_disable_error_type
    _publish_guard(runtime, guard_state)
    return guard_state


async def handle_navigation_route_request_paused(
    runtime: NavigationGuardRuntimePorts,
    event: object,
    policy: BrowserPolicyContract,
    *,
    cdp_client: NavigationCDPClient | None = None,
    session_id: str | None = None,
) -> dict[str, object]:
    event_get = getattr(event, "get", None)
    if isinstance(event, dict):
        payload = event
    elif callable(event_get):
        payload = {
            key: event_get(key)
            for key in (
                "requestId",
                "request_id",
                "request",
                "url",
                "resourceType",
                "resource_type",
                "frameId",
                "frame_id",
                "isMainFrame",
                "is_main_frame",
            )
        }
    elif callable(getattr(event, "model_dump", None)):
        payload = cast(_ModelDumpEvent, event).model_dump()
    else:
        payload = getattr(event, "__dict__", {})
    raw_request = payload.get("request")
    request_get = getattr(raw_request, "get", None)
    if isinstance(raw_request, dict):
        request = raw_request
    elif callable(request_get):
        request = {"url": request_get("url")}
    else:
        request = {}
    request_id = coerce_optional_text(payload.get("requestId") or payload.get("request_id"))
    url = coerce_optional_text(request.get("url") or payload.get("url"))
    resource_type = coerce_optional_text(payload.get("resourceType") or payload.get("resource_type"))
    frame_id = coerce_optional_text(payload.get("frameId") or payload.get("frame_id"))
    is_main_frame = None
    if payload.get("isMainFrame") is not None:
        is_main_frame = bool(payload.get("isMainFrame"))
    elif payload.get("is_main_frame") is not None:
        is_main_frame = bool(payload.get("is_main_frame"))

    def _record_event(receipt: dict[str, object]) -> dict[str, object]:
        # A sender can suspend while other requests update the same history.
        current = runtime.read_state()
        history = current.get("navigation_route_guard_events")
        recent = history[-19:] if isinstance(history, (list, tuple)) else []
        current["navigation_route_guard_events"] = [*recent, receipt]
        runtime.write_state(current)
        return receipt

    if request_id is None:
        return _record_event({
            "action": "ignored",
            "allowed": False,
            "url": url or "",
            "reason": "missing_request_id",
            "error_code": "browser_navigation_guard_event_invalid",
        })
    # One CDP connection multiplexes many tabs. Never use the last selected
    # tab's grant for a different or missing session ID.
    destination_scope = connection_scope(runtime, session_id)
    route_allows_local_target = destination_scope.allows_local_url(url)
    resolved_ips: tuple[str, ...] = ()
    try:
        assert_browser_navigation_allowed(url, policy, allow_local_targets=route_allows_local_target)
        resolved_ips = await resolve_browser_navigation_addresses(
            url,
            allow_local_targets=route_allows_local_target,
        )
        if route_allows_local_target:
            route_allows_local_target = connection_scope(runtime, session_id).allows_local_url(url)
        decision = evaluate_browser_navigation_route_request(
            url,
            policy,
            resource_type=resource_type,
            is_main_frame=is_main_frame,
            request_id=request_id,
            frame_id=frame_id,
            resolved_ips=resolved_ips,
            allow_local_targets=route_allows_local_target,
        )
    except (ValueError, UnicodeError):
        decision = BrowserNavigationRouteDecision(
            allowed=False, url='', reason='route_invalid_url', error_code='browser_navigation_guard_blocked',
            details={'request_id': request_id},
        )
    except BrowserNavigationGuardViolation as exc:
        decision = BrowserNavigationRouteDecision(
            allowed=False,
            url=exc.url,
            reason=f"route_{exc.reason}" if not exc.reason.startswith("route_") else exc.reason,
            error_code=exc.error_code,
            details={
                "resource_type": str(resource_type or "").strip().lower(),
                "request_id": request_id,
                "frame_id": frame_id or "",
                "destination_scope": destination_scope.kind,
                **exc.details,
            },
        )
    client = cdp_client or (await runtime.focused_cdp_session()).cdp_client
    # The decision carries the scope it was judged under, so a receipt shows which
    # destination class allowed or refused this request.
    decision = replace(
        decision,
        details={**decision.details, "destination_scope": destination_scope.kind},
    )
    if decision.allowed and (resource_type or '').lower() == 'document' and is_main_frame is not False:
        # CDP does not always identify the top frame. Unknown is conservative.
        narrow_for_document(runtime, session_id, url)
    action = "continue" if decision.allowed else "abort"
    fetch = client.send.Fetch
    sender = fetch.continueRequest if decision.allowed else fetch.failRequest
    params = {"requestId": request_id}
    if not decision.allowed:
        params["errorReason"] = "BlockedByClient"
    try:
        maybe_result = sender(params=params, session_id=session_id)
        if inspect.isawaitable(maybe_result):
            await maybe_result
    except RuntimeError as exc:
        # Chrome can retire a pause during DNS resolution. cdp_use wraps the
        # structured CDP error in RuntimeError; -32602 alone is not specific.
        error = exc.args[0] if len(exc.args) == 1 else None
        if not (
            isinstance(error, dict)
            and error.get("code") == -32602
            and error.get("message") == "Invalid InterceptionId."
        ):
            raise
        return _record_event({"action": "stale", "attempted_action": action, **decision.to_payload()})
    return _record_event({"action": action, **decision.to_payload()})
