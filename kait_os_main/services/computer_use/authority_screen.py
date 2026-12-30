"""Real policy-filtered display observations and frame-bound native clicks.

This is part of the existing CU authority, not another actuator or grant owner.
The ordinary Tool Gate admits screen/click_screen first. Per-window read/input
rights still come from the current connector snapshot and measured app grants.
"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from dataclasses import replace

from kait_os_main.contracts.computer_use.categories import required_tier_for_request
from kait_os_main.contracts.computer_use.errors import (
    ComputerUseErrorCode, ComputerUseErrorContract, ComputerUsePolicyError,
)
from .authority_results import error_envelope, result_envelope
from .contract_projection import app_descriptor, session_ref
from .observation_capture import store_observation_image
from .policy import assert_windows_computer_use_app_allowed, validate_request
from .screen_surface import ScreenSurfaceService, ScreenSurfaceError
from .session_state import AppBinding


_DRIVER_OVERLAY_CLASS = 'cua.agentcursoroverlay'


def _leased_driver_pid(session) -> int | None:
    """The Cua driver MCP root pid this session leases, or None if unmeasured."""
    adapter = getattr(session, 'adapter', None)
    metadata = getattr(adapter, 'ownership_metadata', None)
    if not callable(metadata):
        return None
    try:
        identity = (metadata() or {}).get('process_identity')
    except Exception:
        return None
    pid = identity.get('pid') if isinstance(identity, Mapping) else None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None


def _is_leased_driver_process(session, pid: int) -> bool:
    """True when pid is the leased driver root or a live descendant of it.

    The lease records the spawned MCP root (``uvx``), while the agent-cursor
    overlay is owned by a ``cua-driver`` descendant, so equality alone is not
    enough. Walking the live parent chain keeps the proof narrow: an unrelated
    process cannot appear below the leased root. If an intermediate process
    died, the chain no longer resolves and the proof fails closed -- the overlay
    is then masked like any other protected surface rather than being revealed.
    """
    root = _leased_driver_pid(session)
    if root is None:
        return False
    if pid == root:
        return True
    try:
        import psutil
    except Exception:
        return False
    try:
        current = psutil.Process(pid)
        for _ in range(16):
            parent = current.ppid()
            if parent == root:
                return True
            if not isinstance(parent, int) or parent <= 0:
                return False
            current = psutil.Process(parent)
    except Exception:
        return False
    return False


class ComputerUseScreenMixin:
    def _screen_service(self, session):
        scope = f'{session.public_session_id}:{session.owner_generation}:{session.generation}:{session.call_ai_instance_id}'
        service = getattr(session, 'screen_surface', None)
        if service is not None and service.scope_key != scope:
            service.close()
            service = None
        if service is None:
            def owned_overlay(binding):
                probe = getattr(session.indicator, 'owns_window', None)
                if callable(probe) and probe(binding.pid, binding.window_id) is True:
                    return True
                # The leased driver's agent-cursor overlay is this session's own
                # instrument: a click-through plane that draws only the cursor.
                # Prove it by the driver's own overlay window class AND ownership
                # by the leased driver process -- never by title, name or a
                # guessed pid. Every other safety fact remains mandatory in
                # ScreenSurfaceService._excluded, so this stays a narrow ownership
                # proof rather than a category exception.
                identity = binding.identity
                if (identity is None
                        or str(identity.surface_class).lower() != _DRIVER_OVERLAY_CLASS):
                    return False
                return _is_leased_driver_process(session, binding.pid)
            service = ScreenSurfaceService(self._host_platform, scope_key=scope, max_age_seconds=30,
                                           exclude_window=owned_overlay)
            session.screen_surface = service
        return service

    def _screen_permissions(self, session, click_request=None):
        # The screen action is already admitted by the SAME shared gate. This
        # callback additionally fences every native read against live CU scope.
        expected = (session.public_session_id, session.owner_generation, session.generation,
                    session.call_ai_instance_id)
        def desktop():
            if (not session.active or session.cancelled or session.call_policy is None
                    or not session.call_policy.enabled
                    or expected != (session.public_session_id, session.owner_generation,
                                    session.generation, session.call_ai_instance_id)):
                raise ScreenSurfaceError('screen_session_or_policy_changed')
            self._require_visible_control(session)
        def window(binding, operation):
            desktop()
            if binding.identity is None:
                raise ScreenSurfaceError('screen_window_identity_unverified')
            measured = AppBinding(
                app_ref=binding.app_ref or f'screen_app_{binding.pid}_{binding.window_id}',
                name=binding.app_name, process_name=binding.process_name, pid=binding.pid,
                running=True, active=False, launch_identity=None, identity=binding.identity,
                process_instance_id=binding.process_instance_id,
            )
            tier = required_tier_for_request(click_request) if operation == 'input' and click_request else 'read'
            assert_windows_computer_use_app_allowed(
                app_descriptor(session, self._host, measured), self._policy,
                session=session_ref(session, self._host), expected_ref=measured.app_ref,
                config=session.call_policy, required_tier=tier,
            )
        return desktop, window

    async def _screen(self, request, *, session, context):
        service = self._screen_service(session)
        desktop, window = self._screen_permissions(session)
        try:
            frame = await asyncio.to_thread(service.capture_screen,
                authorize_desktop=desktop, authorize_window=window, monitor_id=request.monitor_id)
            pixels = base64.b64encode(frame.png).decode('ascii')
            asset = await store_observation_image(session, pixels, title='Computer Use desktop observation')
            desktop()
            # Assets contain masked pixels only. Never store or return raw display data.
            return result_envelope(
                action='screen', status='observed', ok=True, session=session,
                summary='Captured the actual display; only currently permitted visible surfaces are revealed.',
                screen_frame={**frame.metadata, 'screenshot': asset},
                output_segments=[{'type':'image_url', 'image_url':{
                    'url':f'data:image/png;base64,{pixels}', 'detail':'auto'}}],
            )
        except ScreenSurfaceError as exc:
            return self._screen_refusal('screen', session, exc.code, exc.diagnostics)

    async def _click_screen(self, request, *, session, context):
        service = self._screen_service(session)
        # Reuse the native click's exact modifier/button tier, not a new input rule.
        click = validate_request('click', {
            'x':0, 'y':0,
            **{k:v for k,v in request.to_dict().items()
               if k in {'mouse_button','click_count','modifiers'}},
        }, limits=self._limits)
        desktop, window = self._screen_permissions(session, click)
        try:
            target = await asyncio.to_thread(service.resolve_screen_target,
                request.frame_id, request.x, request.y,
                coordinate_space=request.coordinate_space or 'image_pixel',
                authorize_desktop=desktop, authorize_window=window)
            measured = target.window
            # Register only the exact measured root/process instance in this CU
            # generation. No title, nearest-window or selected-target fallback.
            ref = session.issue_window_ref(pid=measured.pid, window_id=measured.window_id,
                                           process_instance_id=measured.process_instance_id,
                                           window_instance_id=measured.window_instance_id)
            measured = replace(measured, window_ref=ref,
                               discovery_generation=session.window_discovery_generation)
            session.windows[ref] = measured
            observed = await self._observe(validate_request('observe', {'window_ref':ref}),
                                           session=session, context=context)
            if not observed.get('ok'):
                return {**observed, 'action':'click_screen', 'basis_frame_id':request.frame_id}
            observation_id = observed['observation']['observation_id']
            observation = session.observations[observation_id]
            coords = observation.coordinate_frame
            if not all(k in coords for k in ('origin_x','origin_y','scale_x','scale_y')):
                raise ScreenSurfaceError('screen_target_coordinate_frame_unverified')
            x = round((target.screen_x - coords['origin_x']) / coords['scale_x'])
            y = round((target.screen_y - coords['origin_y']) / coords['scale_y'])
            admitted = replace(click, window_ref=ref, observation_id=observation_id, x=x, y=y,
                               delivery='visible')
            admitted = validate_request('click', {k:v for k,v in admitted.to_dict().items() if k != 'action'},
                                        limits=self._limits)
            # Fresh native window observation must not silently rebind the
            # earlier full-display intent to a changed/occluded target.
            await asyncio.to_thread(service.validate_target, target,
                authorize_desktop=desktop, authorize_window=window)
            def before_event():
                service.validate_target(target,authorize_desktop=desktop,authorize_window=window)
            result = await self._input(admitted, session=session, context=context,
                                       screen_target_guard=before_event)
            return {**result, 'action':'click_screen', 'basis_frame_id':request.frame_id}
        except ScreenSurfaceError as exc:
            return self._screen_refusal('click_screen', session, exc.code, exc.diagnostics)
        finally:
            # One coordinate frame never authorizes a second gesture after a
            # potentially mutating click. A fresh screen() is explicit.
            await self._close_screen_surface(session)

    @staticmethod
    def _screen_refusal(action, session, cause, diagnostics=None):
        code = (ComputerUseErrorCode.STALE_OBSERVATION if 'stale' in cause
                else ComputerUseErrorCode.POLICY_DENIED if cause == 'screen_no_visible_granted_surface'
                else ComputerUseErrorCode.BACKEND_ERROR)
        return error_envelope(action=action, session=session, error=ComputerUseErrorContract(
            code=code, message='Desktop observation/target could not be admitted; no screen input was sent.',
            hint=(('The desktop is covered by a full-screen window that cannot be shown (protected, '
                   'elevated, or translucent), so no authorized surface remains visible. Observe a '
                   'specific window with action=observe instead, or bring the intended app to the '
                   'foreground, or minimize or close the covering full-screen window, then call '
                   'screen() again; protected surfaces stay masked.')
                  if cause == 'screen_no_visible_granted_surface'
                  else 'Observe the desktop again and inspect the current target; do not replay old coordinates.'),
            retryable=False, details={'cause':cause, 'input_replay_safe':False,
                                      **({'diagnostics':diagnostics} if diagnostics else {})},
        ))

    @staticmethod
    async def _close_screen_surface(session):
        service = getattr(session, 'screen_surface', None)
        if service is None:
            return True
        try:
            await asyncio.to_thread(service.close)
        except Exception:
            return False
        session.screen_surface = None
        return True
