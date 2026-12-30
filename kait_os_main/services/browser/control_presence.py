from __future__ import annotations

import uuid

from kait_os_main.contracts.browser import (
    BrowserActionKind,
    BrowserActionLifecycleUpdate,
    BrowserActionRequest,
    BrowserActionResult,
    BrowserControlPointerUpdate,
    BrowserControlPresenceUpdate,
    BrowserSessionContract,
    SurfaceSessionContract,
    is_browser_mutation_action,
)
from kait_os_main.utils.text_coercion import coerce_optional_text


def browser_control_action_id(browser_session_id: str, action_kind: str) -> str:
    normalized_session_id = coerce_optional_text(browser_session_id) or "unknown"
    normalized_action_kind = coerce_optional_text(action_kind) or "action"
    return f"browser-action:{normalized_session_id}:{normalized_action_kind}:{uuid.uuid4()}"


def _viewport_id(
    browser_session: BrowserSessionContract,
    surface_session: SurfaceSessionContract,
) -> str | None:
    return coerce_optional_text(browser_session.viewport_id) or coerce_optional_text(surface_session.viewport_id)


def _owner_profile_id(surface_session: SurfaceSessionContract) -> str | None:
    return coerce_optional_text(surface_session.owner_profile_id) or coerce_optional_text(surface_session.user_id)


def _operator_identity(
    browser_session: BrowserSessionContract,
    surface_session: SurfaceSessionContract,
) -> tuple[str, str | None, str | None]:
    operator_ai_id = coerce_optional_text(browser_session.operator_ai_id) or coerce_optional_text(
        surface_session.operator_ai_id
    )
    if operator_ai_id:
        return "ai", operator_ai_id, operator_ai_id
    return "system", None, None


def _action_label(request: BrowserActionRequest) -> str:
    target = request.describe_target()
    if target:
        return f"{request.kind.value} {target}"
    if request.kind is BrowserActionKind.WAIT:
        return f"wait {request.describe_wait_condition()}"
    return request.kind.value


def _explicit_target_id(request: BrowserActionRequest) -> str | None:
    params = request.params if isinstance(request.params, dict) else {}
    return coerce_optional_text(params.get("target_id") or params.get("targetId"))


def _action_target(
    browser_session: BrowserSessionContract,
    request: BrowserActionRequest,
    result: BrowserActionResult | None,
) -> tuple[str | None, bool]:
    """The tab an action names, and whether it runs behind the visible tab.

    Tab-management actions name a tab to act *on* in the strip, not a tab to act *in*.
    An explicit tab that is not the session's current tab is a background tab; a
    runtime result that reports ``background_target`` settles it.
    """
    if request.kind in {BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}:
        return None, False
    target_id = _explicit_target_id(request)
    if target_id is None:
        return None, False
    if _payload_dict(result).get("background_target") is True:
        return target_id, True
    return target_id, target_id != coerce_optional_text(browser_session.current_target_id)


def _payload_dict(result: BrowserActionResult | None) -> dict[str, object]:
    if result is None or not isinstance(result.payload, dict):
        return {}
    return dict(result.payload)


def _dict_payload(value: object) -> dict[str, object] | None:
    return dict(value) if isinstance(value, dict) else None


def _coordinate_pair(request: BrowserActionRequest, result: BrowserActionResult | None) -> tuple[float, float] | None:
    if request.x is not None and request.y is not None:
        return float(request.x), float(request.y)

    payload = _payload_dict(result)
    for key in ("resolved_target", "target", "point", "mouse_position"):
        candidate = _dict_payload(payload.get(key))
        if candidate is None:
            continue
        x = candidate.get("x")
        y = candidate.get("y")
        if x is None or y is None:
            continue
        try:
            return float(x), float(y)
        except (TypeError, ValueError):
            continue
    return None


def _pointer_phase_and_kind(request: BrowserActionRequest) -> tuple[str, str | None] | None:
    if request.kind in {BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK}:
        return "click", "click"
    if request.kind is BrowserActionKind.MOUSE_MOVE:
        return "move", "mousemove"
    if request.kind is BrowserActionKind.MOUSE_DOWN:
        return "down", "mousemove"
    if request.kind is BrowserActionKind.MOUSE_UP:
        return "up", "mousemove"
    if request.kind in {BrowserActionKind.SCROLL, BrowserActionKind.MOUSE_WHEEL, BrowserActionKind.SCROLL_INTO_VIEW}:
        return "scroll", "scroll"
    if request.kind is BrowserActionKind.DRAG_AND_DROP:
        return "drag", "drag"
    return None


def _basis_frame_id(
    browser_session: BrowserSessionContract,
    surface_session: SurfaceSessionContract,
    result: BrowserActionResult | None,
) -> str | None:
    payload = _payload_dict(result)
    for key in ("basis_frame_id", "frame_id"):
        normalized = coerce_optional_text(payload.get(key))
        if normalized:
            return normalized

    viewport_id = _viewport_id(browser_session, surface_session)
    if viewport_id is None:
        return None
    target_id = (
        coerce_optional_text(browser_session.current_target_id)
        or coerce_optional_text(browser_session.current_url)
        or "current"
    )
    return f"{browser_session.browser_session_id}:{viewport_id}:{target_id}:viewport_css"


def _viewport_frame(result: BrowserActionResult | None) -> dict[str, object] | None:
    payload = _payload_dict(result)
    for key in ("viewport_frame", "coordinate_space", "coordinateSpace", "display_snapshot"):
        candidate = _dict_payload(payload.get(key))
        if candidate is not None:
            return candidate
    return None


class BrowserControlPresenceProjector:
    """Build browser control presence events above runtime adapters.

    The projector deliberately produces visual/presence metadata only.  It does
    not grant permission, select sessions, or bypass viewport/browser owner
    guards; callers must route the returned events through the already-guarded
    concrete viewport/browser session stream.
    """

    def __init__(self) -> None:
        self._sequence_by_browser_session_id: dict[str, int] = {}

    def should_emit_for_request(self, request: BrowserActionRequest) -> bool:
        return is_browser_mutation_action(request.kind)

    def _next_sequence(self, browser_session_id: str) -> int:
        current = self._sequence_by_browser_session_id.get(browser_session_id, 0) + 1
        self._sequence_by_browser_session_id[browser_session_id] = current
        return current

    def _common_kwargs(
        self,
        *,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        action_id: str,
    ) -> dict[str, object]:
        operator_kind, operator_ai_id, operator_label = _operator_identity(browser_session, surface_session)
        return {
            "event_id": "",
            "browser_session_id": browser_session.browser_session_id,
            "viewport_id": _viewport_id(browser_session, surface_session),
            "sequence": self._next_sequence(browser_session.browser_session_id),
            "action_id": action_id,
            "operator_kind": operator_kind,
            "operator_ai_id": operator_ai_id,
            "operator_label": operator_label,
        }

    def _presence_event(
        self,
        *,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        request: BrowserActionRequest,
        action_id: str,
        state: str,
        label: str,
        result: BrowserActionResult | None = None,
    ) -> dict[str, object] | None:
        viewport_id = _viewport_id(browser_session, surface_session)
        owner_profile_id = _owner_profile_id(surface_session)
        if viewport_id is None or owner_profile_id is None:
            return None
        target_id, background_target = _action_target(browser_session, request, result)
        return BrowserControlPresenceUpdate(
            **self._common_kwargs(
                browser_session=browser_session,
                surface_session=surface_session,
                action_id=action_id,
            ),
            surface_session_id=surface_session.surface_session_id,
            owner_profile_id=owner_profile_id,
            semantic_owner_id=coerce_optional_text(surface_session.semantic_owner_id)
            or coerce_optional_text(browser_session.semantic_owner_id),
            authority_owner_kind=coerce_optional_text(surface_session.authority_owner_kind)
            or coerce_optional_text(browser_session.authority_owner_kind),
            bound_ai_id=coerce_optional_text(surface_session.bound_ai_id),
            state=state,  # type: ignore[arg-type]
            action_kind=request.kind.value,
            label=label,
            target_id=target_id,
            background_target=background_target,
        ).to_dict()

    def build_started_events(
        self,
        *,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        request: BrowserActionRequest,
        action_id: str,
    ) -> list[dict[str, object]]:
        label = _action_label(request)
        target_id, background_target = _action_target(browser_session, request, None)
        events: list[dict[str, object]] = [
            BrowserActionLifecycleUpdate(
                **self._common_kwargs(
                    browser_session=browser_session,
                    surface_session=surface_session,
                    action_id=action_id,
                ),
                action_kind=request.kind.value,
                phase="started",
                label=label,
                target_id=target_id,
                background_target=background_target,
            ).to_dict()
        ]
        presence = self._presence_event(
            browser_session=browser_session,
            surface_session=surface_session,
            request=request,
            action_id=action_id,
            state="controlling",
            label=label,
        )
        if presence is not None:
            events.append(presence)
        return events

    def build_completed_events(
        self,
        *,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        request: BrowserActionRequest,
        result: BrowserActionResult,
        action_id: str,
    ) -> list[dict[str, object]]:
        label = _action_label(request)
        target_id, background_target = _action_target(browser_session, request, result)
        events: list[dict[str, object]] = []
        # A pointer is drawn over the visible tab; a background action has no place there.
        pointer = None if background_target else self._pointer_event(
            browser_session=browser_session,
            surface_session=surface_session,
            request=request,
            result=result,
            action_id=action_id,
        )
        if pointer is not None:
            events.append(pointer)

        phase = "settled" if result.success else "failed"
        events.append(
            BrowserActionLifecycleUpdate(
                **self._common_kwargs(
                    browser_session=browser_session,
                    surface_session=surface_session,
                    action_id=action_id,
                ),
                action_kind=request.kind.value,
                phase=phase,  # type: ignore[arg-type]
                label=label,
                error=result.error,
                target_id=target_id,
                background_target=background_target,
            ).to_dict()
        )
        presence = self._presence_event(
            browser_session=browser_session,
            surface_session=surface_session,
            request=request,
            action_id=action_id,
            state="released" if result.success else "failed",
            label=label,
            result=result,
        )
        if presence is not None:
            events.append(presence)
        return events

    def build_failed_events(
        self,
        *,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        request: BrowserActionRequest,
        action_id: str,
        error: BaseException,
    ) -> list[dict[str, object]]:
        failure_result = BrowserActionResult(kind=request.kind, success=False, payload={}, error=str(error))
        return self.build_completed_events(
            browser_session=browser_session,
            surface_session=surface_session,
            request=request,
            result=failure_result,
            action_id=action_id,
        )

    def _pointer_event(
        self,
        *,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        request: BrowserActionRequest,
        result: BrowserActionResult,
        action_id: str,
    ) -> dict[str, object] | None:
        pointer_descriptor = _pointer_phase_and_kind(request)
        if pointer_descriptor is None:
            return None
        coordinates = _coordinate_pair(request, result)
        if coordinates is None:
            return None
        basis_frame_id = _basis_frame_id(browser_session, surface_session, result)
        viewport_id = _viewport_id(browser_session, surface_session)
        if basis_frame_id is None or viewport_id is None:
            return None
        phase, action_kind = pointer_descriptor
        x, y = coordinates
        return BrowserControlPointerUpdate(
            **self._common_kwargs(
                browser_session=browser_session,
                surface_session=surface_session,
                action_id=action_id,
            ),
            basis_frame_id=basis_frame_id,
            x=x,
            y=y,
            phase=phase,  # type: ignore[arg-type]
            action_kind=action_kind,  # type: ignore[arg-type]
            viewport_frame=_viewport_frame(result),
        ).to_dict()
