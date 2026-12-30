"""Projection from private runtime bindings into neutral policy contracts.

The facts come from the host platform's own measurement
(``MeasuredIdentity`` on the app and window bindings: categories, command
surface, elevation, secure input, measured app id and window class), never
from the Cua driver's JSON and never from titles. A binding the host has not
measured is projected as ``unresolved`` with unknown elevation, which the
neutral policy refuses. ``access_granted`` is whether the calling AI holds a
grant for the measured identity (``ComputerUseSession.holds_grant``; an
unmeasured binding never does). This module keeps no protected-name tables:
the one Windows owner of those is ``windows_classifier.py``.
"""

from __future__ import annotations

from kait_os_main.contracts.computer_use.categories import UNRESOLVED_APP_CATEGORY
from kait_os_main.contracts.computer_use.models import (
    AppDescriptor,
    ComputerUseElevation,
    ComputerUseHostBinding,
    ComputerUseObservation,
    ComputerUseOpaqueRef,
    ComputerUseRefKind,
    ComputerUseSessionRef,
    SurfaceDescriptor,
)

from .session_state import (
    AppBinding,
    ComputerUseSession,
    ElementBinding,
    MeasuredIdentity,
    ObservationBinding,
    WindowBinding,
)

_UNMEASURED = MeasuredIdentity(categories=frozenset({UNRESOLVED_APP_CATEGORY}))


def _measured(identity: MeasuredIdentity | None) -> MeasuredIdentity:
    """The binding's measurement, or an explicit "not measured" (refused)."""
    return identity if isinstance(identity, MeasuredIdentity) else _UNMEASURED


def _app_id(app: AppBinding | None) -> str | None:
    # The measured identity (image path or AUMID) first. Before measurement an
    # AUMID is still a stable package identity; a catalog command line is not.
    if app is not None and app.identity is not None and app.identity.app_id:
        return app.identity.app_id
    identity = app.launch_identity if app is not None else None
    aumid = identity.get("aumid") if isinstance(identity, dict) else None
    return aumid if isinstance(aumid, str) and aumid.strip() else None


def session_ref(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
) -> ComputerUseSessionRef:
    return ComputerUseSessionRef(
        session_id=session.public_session_id,
        user_id=session.user_id,
        host=host,
    )


def opaque_ref(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    ref: str,
    kind: ComputerUseRefKind,
) -> ComputerUseOpaqueRef:
    return ComputerUseOpaqueRef(
        opaque_id=ref,
        kind=kind,
        session_id=session.public_session_id,
        host_id=host.host_id,
    )


def app_descriptor(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    app: AppBinding,
) -> AppDescriptor:
    identity = _measured(app.identity)
    return AppDescriptor(
        ref=opaque_ref(session, host, app.app_ref, ComputerUseRefKind.APP),
        app_id=_app_id(app),
        process_name=app.process_name or None,
        pid=app.pid or None,
        display_name=app.name,
        categories=tuple(identity.categories),
        # A catalog entry has no process, hence no measured privilege.
        elevation=identity.elevation if app.pid > 0 else ComputerUseElevation.UNKNOWN,
        access_granted=session.holds_grant(app.identity),
    )


def window_ref(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    window: WindowBinding,
) -> ComputerUseOpaqueRef:
    return opaque_ref(session, host, window.window_ref, ComputerUseRefKind.WINDOW)


def _surface(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    window: WindowBinding,
    ref: ComputerUseOpaqueRef,
    element: ElementBinding | None,
) -> SurfaceDescriptor:
    app = session.apps.get(window.app_ref or "")
    identity = _measured(window.identity)
    return SurfaceDescriptor(
        ref=ref,
        app_ref=(
            opaque_ref(session, host, app.app_ref, ComputerUseRefKind.APP)
            if app is not None
            else None
        ),
        app_id=identity.app_id or _app_id(app),
        process_name=window.process_name or None,
        pid=window.pid,
        display_name=window.app_name or None,
        categories=tuple(identity.categories),
        title=window.title or None,
        surface_class=window.window_class,
        element_role=(element.role or None) if element is not None else None,
        element_name=(element.label or None) if element is not None else None,
        elevation=identity.elevation,
        is_secure_input=identity.secure_input,
        # A locked or secure input desktop is refused by the host's desktop
        # guard before any surface is judged; a lock-screen process is the
        # mandatory secure_surface category.
        is_locked=False,
        is_password_field=element.secure_field if element is not None else False,
        command_surface=identity.command_surface,
        access_granted=session.holds_grant(window.identity),
    )


def window_surface(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    window: WindowBinding,
) -> SurfaceDescriptor:
    return _surface(session, host, window, window_ref(session, host, window), None)


def element_surface(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    window: WindowBinding,
    element: ElementBinding,
) -> SurfaceDescriptor:
    return _surface(
        session,
        host,
        window,
        opaque_ref(session, host, element.element_ref, ComputerUseRefKind.ELEMENT),
        element,
    )


def observation_contract(
    session: ComputerUseSession,
    host: ComputerUseHostBinding,
    window: WindowBinding,
    observation: ObservationBinding,
) -> ComputerUseObservation:
    return ComputerUseObservation(
        observation_id=observation.observation_id,
        session=session_ref(session, host),
        window_ref=window_ref(session, host, window),
        captured_at=observation.captured_at_utc,
        expires_at=observation.expires_at_utc,
        width=observation.screenshot_width,
        height=observation.screenshot_height,
        surface=window_surface(session, host, window),
    )


__all__ = [
    "app_descriptor",
    "element_surface",
    "observation_contract",
    "opaque_ref",
    "session_ref",
    "window_ref",
    "window_surface",
]
