"""Efficient session-targeted input execution with automatic refresh/fallback."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any
from dataclasses import replace

from kait_os_main.contracts.computer_use.actions import COMPUTER_USE_RELEASE_ACTIONS
from kait_os_main.contracts.computer_use.categories import (
    request_uses_keyboard,
    required_tier_for_request,
)
from kait_os_main.contracts.computer_use.errors import (
    ComputerUseErrorCode,
    ComputerUseErrorContract,
    ComputerUseGuardStop,
    ComputerUsePolicyError,
)
from kait_os_main.contracts.computer_use.keys import ComputerUseKeyChordKind
from kait_os_main.contracts.computer_use.models import ComputerUseAction

from . import decision_audit
from .action_mapping import build_cua_action
from .runtime_adapters import ComputerUseRuntimeError
from .authority_results import (
    backend_error,
    backend_verified,
    background_unavailable,
    driver_summary,
    error_envelope,
    public_target,
    result_envelope,
)
from .contract_projection import (
    element_surface,
    observation_contract,
    session_ref,
    window_ref,
    window_surface,
)
from .policy import (
    assert_windows_computer_use_action_allowed,
    request_key_chord_kinds,
    sensitive_field_input_allowed,
    surface_tier_grant,
    system_key_combos_allowed,
)
from .session_state import (
    ComputerUseSession,
    ElementBinding,
    ObservationBinding,
    WindowBinding,
)

if TYPE_CHECKING:
    from kait_os_main.contracts.computer_use.models import ComputerUseActionRequest

    from .runtime_adapters import NormalizedRuntimeResult



logger = logging.getLogger(__name__)


def _observation_failure(stage: str, exc: Exception) -> dict[str, str]:
    """Closed diagnostics: never serialize backend messages, contents or stacks."""
    exception_class = next((kind.__name__ for kind in (
        ComputerUsePolicyError, ComputerUseRuntimeError, TimeoutError, OSError,
        ValueError, TypeError, KeyError, RuntimeError,
    ) if isinstance(exc, kind)), "Exception")
    cause = {
        "Related foreground app identity unavailable": "related_app_identity_unavailable",
        "Related foreground is unavailable or not permitted": "related_target_unavailable_or_filtered",
        "Related foreground changed during reconciliation": "related_foreground_changed",
        "Related foreground visibility did not settle": "related_visibility_unsettled",
        "Related foreground settlement cancelled": "related_settlement_cancelled",
        "Minimized window cannot provide a reliable screenshot": "window_minimized",
    }.get(str(exc), "observation_failed")
    if isinstance(exc, ComputerUsePolicyError):
        cause = exc.error.code.value
    return {"stage": stage, "exception_class": exception_class, "cause": cause}

# Visible runtime refusals made before anything is sent, as policy decisions:
# cause -> (public cause, message).
_VISIBLE_POLICY_REFUSALS = {
    "system_key_combo_not_allowed": (
        "system_key_combo",
        "A key combination in this input is a system key combination the owner has not allowed; nothing was sent.",
    ),
    "protected_key_chord": (
        "protected_key_chord",
        "A key combination in this input is never sent by Computer Use; nothing was sent.",
    ),
}

# Per-event guard stops that are policy decisions (the same input would be
# refused again): cause -> (code, details, message, hint). Never retryable and
# never a backend error. A guard that could not *measure* stays a backend error.
_GUARD_POLICY_STOPS: dict[str, tuple[ComputerUseErrorCode, dict[str, str], str, str]] = {
    ComputerUseGuardStop.AGENT_CONTROL_TITLE.value: (
        ComputerUseErrorCode.POLICY_DENIED,
        {"cause": ComputerUseGuardStop.AGENT_CONTROL_TITLE.value},
        "Visible input stopped: the target window now shows KAIT's own control UI. Do not replay the input.",
        "Computer Use never sends input to KAIT's own control UI (KAIT Studio). Use another window.",
    ),
    ComputerUseGuardStop.KEYBOARD_FOCUS_OUTSIDE_TARGET.value: (
        ComputerUseErrorCode.POLICY_DENIED,
        {"cause": ComputerUseGuardStop.KEYBOARD_FOCUS_OUTSIDE_TARGET.value},
        "Visible input stopped before a key: the keyboard focus is outside the target window. Do not replay the input.",
        "Keys go only to the target window. Observe again and click the target's field so it has the keyboard focus.",
    ),
    ComputerUseGuardStop.KEYBOARD_FOCUS_IN_CONSOLE.value: (
        ComputerUseErrorCode.POLICY_DENIED,
        {"cause": ComputerUseGuardStop.KEYBOARD_FOCUS_IN_CONSOLE.value},
        "Visible input stopped before a key: the keyboard focus is a console window inside the target. Do not replay the input.",
        "A console window is a terminal, whatever app shows it; keys are not sent to it through another app.",
    ),
    ComputerUseGuardStop.SENSITIVE_FIELD_FOCUS.value: (
        ComputerUseErrorCode.PROTECTED_SURFACE,
        {"matched_rule": "credential_element", "cause": ComputerUseGuardStop.SENSITIVE_FIELD_FOCUS.value},
        "Visible input stopped before a key: the keyboard focus is a password field. Do not replay the input.",
        "The owner decides this with the Computer Use connector setting allow_sensitive_field_input.",
    ),
}

# Guard stops during window activation. Physical input means the owner is using
# this computer right now: Computer Use yields and the same activation can
# succeed once they pause, so it is retryable. Reporting it as a non-retryable
# backend error claimed a permanent system failure for an ordinary, expected
# condition and told the caller never to try again.
_ACTIVATION_GUARD_STOPS: dict[str, tuple[ComputerUseErrorCode, bool, str, str]] = {
    "physical_mouse_input": (
        ComputerUseErrorCode.OWNER_UNAVAILABLE, True,
        "Window selection stopped: the owner is using this computer's mouse. Nothing was dispatched.",
        "Computer Use yields to the owner's own input. Retry this activation once the owner pauses.",
    ),
    "physical_keyboard_input": (
        ComputerUseErrorCode.OWNER_UNAVAILABLE, True,
        "Window selection stopped: the owner is using this computer's keyboard. Nothing was dispatched.",
        "Computer Use yields to the owner's own input. Retry this activation once the owner pauses.",
    ),
    "target_window_destroyed": (
        ComputerUseErrorCode.WINDOW_NOT_FOUND, False,
        "Window selection stopped: the target window was destroyed. Do not replay the activation.",
        "Use list_windows to choose a current window; the previous window_ref no longer exists.",
    ),
    "session_cancelled": (
        ComputerUseErrorCode.STOPPED, False,
        "Window selection stopped: the session was cancelled. Do not replay the activation.",
        "Start a new Computer Use session before selecting a window.",
    ),
}


class ComputerUseInputMixin:
    """Methods mixed into :class:`DesktopComputerUseAuthority`."""

    async def _input(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
        context: dict[str, Any],
        screen_target_guard=None,
    ) -> dict[str, Any]:
        action = request.action.value
        if request.action in COMPUTER_USE_RELEASE_ACTIONS:
            return await self._release_visible(request, session=session)
        if screen_target_guard is None and getattr(session, "screen_surface", None) is not None:
            if not await self._close_screen_surface(session):
                return error_envelope(action=action, session=session, error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.BACKEND_ERROR,
                    message="Desktop frame cleanup is pending; no input was sent.",
                    hint="End the owned Computer Use session before attempting more input.",
                    retryable=False, details={"cause":"screen_watch_cleanup_pending"},
                ))
        # A minimized target has no capture geometry, so no coordinate input can
        # be prepared for it. Report the exact cause and the one action that
        # repairs it; a backend failure here read like a dead session and sent
        # the caller to start a new session, which never restores a window.
        # Cached binding only: a preflight refresh here would add a driver round
        # trip to every input, and a stale cache is still covered by the
        # WindowMinimized cause carried out of the capture layer.
        cached_target = session.windows.get(
            str(request.window_ref or session.active_window_ref or "")
        )
        if cached_target is not None and cached_target.minimized:
            session.invalidate_observations()
            return result_envelope(
                action=action, status="error", ok=False, session=session,
                target=public_target(cached_target), dispatch_state="not_dispatched",
                observation_state="unavailable",
                summary="The target window is minimized; restore it before input.",
                error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.BACKEND_ERROR,
                    message="A minimized window cannot provide reliable input geometry.",
                    retryable=False,
                    hint="Use activate_window with this window_ref to restore the exact authorized window, then use its fresh observation. No input was dispatched.",
                    details={"cause": "window_minimized"},
                ).to_dict(),
            )
        window, observation, element = await self._resolve_input_authority(
            request,
            session=session,
        )
        self._require_visible_control(session)
        visible = request.delivery == "visible" or (
            request.delivery is None and request.element_ref is None
            and action != "set_value"
        )
        if visible:
            return await self._visible_input(request, session, window, observation, element,
                **({'before_event':screen_target_guard} if screen_target_guard is not None else {}))
        if (session.visible_input is not None
                and session.visible_input.state().get("cleanup_pending")
                and not session.visible_input.release_all()):
            return {
                **backend_error(action=action, session=session, outcome_unknown=False, cause="input_cleanup_pending"),
                "dispatch_state": "not_dispatched",
                "input_state": session.visible_input.state(),
                "observation_state": "not_requested",
                "effect_state": "unverified",
            }
        if session.visible_input is not None and session.visible_input.held:
            session.visible_input.release_all()
            return backend_error(action=action, session=session, outcome_unknown=False,
                                 cause="held_input_delivery_change")
        await self._preflight_window(session, window, require_unchanged=True)
        # Background delivery is judged exactly like visible input: the same
        # re-measured target, tier, sequence children and credential rule.
        window, observation, element = await self._resolve_input_authority(
            replace(request, observation_id=observation.observation_id), session=session,
        )
        self._require_visible_control(session)
        driver_tool, driver_arguments, _ = build_cua_action(
            public_action=request.action.value,
            request=request.to_dict(),
            driver_session_id=session.driver_session_id,
            window=window,
            observation=observation,
            delivery_mode="background",
        )
        # Admitted (target, tier, chords, key names): one audit record.
        self._audit_admitted_input(request, session, window, element)
        used_foreground_fallback = False
        generation = session.generation
        try:
            result = await session.adapter.call_tool(driver_tool, driver_arguments)
        except Exception:
            self._mark_cancelled(session, "runtime_exception")
            await self._force_close(session)
            return backend_error(
                action=request.action.value,
                session=session,
                outcome_unknown=True,
                cause="runtime_exception",
            )
        if session.cancelled or session.generation != generation:
            return self._cancelled_during_action(request.action.value, session)
        if result.structured_content.get("code") == "outcome_unknown":
            return await self._runtime_timeout(request.action.value, session)
        if background_unavailable(result) and request.delivery == "background":
            return backend_error(action=request.action.value, session=session,
                                 outcome_unknown=False, cause="background_unavailable")
        if background_unavailable(result) and request.delivery != "background":
            if "delivery_mode" not in driver_arguments:
                return backend_error(
                    action=request.action.value,
                    session=session,
                    outcome_unknown=False,
                    cause="foreground_fallback_not_supported",
                )
            if request_key_chord_kinds(request, self._host_platform.classify_key_chord) - {
                ComputerUseKeyChordKind.NORMAL
            }:
                # A system key combination never takes the driver's foreground
                # path (SendInput after a foreground swap, outside the guard).
                return backend_error(
                    action=request.action.value,
                    session=session,
                    outcome_unknown=False,
                    cause="system_key_combo_foreground_fallback",
                )
            driver_arguments = {
                **driver_arguments,
                "delivery_mode": "foreground",
            }
            # The background refusal was non-dispatching, but its RPC can have
            # outlived this target or observation. Revalidate before fallback.
            await self._preflight_window(session, window, require_unchanged=True)
            # The foreground fallback passes the same tier admission again.
            window, observation, element = await self._resolve_input_authority(
                replace(request, observation_id=observation.observation_id), session=session,
            )
            self._require_visible_control(session)
            used_foreground_fallback = True
            try:
                result = await session.adapter.call_tool(
                    driver_tool,
                    driver_arguments,
                )
            except Exception:
                self._mark_cancelled(session, "runtime_exception")
                await self._force_close(session)
                return backend_error(
                    action=request.action.value,
                    session=session,
                    outcome_unknown=True,
                    cause="runtime_exception",
                )
            if session.cancelled or session.generation != generation:
                return self._cancelled_during_action(request.action.value, session)
            if result.structured_content.get("code") == "outcome_unknown":
                return await self._runtime_timeout(request.action.value, session)
        if result.is_error:
            session.invalidate_observations()
            if result.structured_content.get("code") == "foreground_scroll_target_unverified":
                return backend_error(
                    action=request.action.value, session=session, outcome_unknown=False,
                    cause="foreground_scroll_target_unverified",
                )
            return backend_error(
                action=request.action.value,
                session=session,
                outcome_unknown=True,
                cause="backend_action_error",
            )
        session.touch_driver_session()
        session.pending_foreground = None
        return await self._refresh_after_action(
            public_action=request.action.value,
            session=session,
            window=window,
            before_observation=observation,
            driver_result=result,
            element=element,
            request=request,
            driver_tool=driver_tool,
            driver_arguments=driver_arguments,
            foreground_fallback=used_foreground_fallback,
        )

    def _audit_admitted_input(self, request, session, window, element, *, grant=None) -> None:
        """One audit record for an input call the policy admitted (request level;
        a later per-event refusal leaves its own record)."""
        try:
            if grant is None:
                grant = surface_tier_grant(window_surface(session, self._host, window), session.call_policy)
            tier, category = grant.for_input(keyboard=request_uses_keyboard(request))
            decision_audit.record_allowed(
                action=request.action.value,
                config=session.call_policy,
                identity=window.identity,
                target_kind="element" if element is not None else "window",
                tier=tier,
                required_tier=required_tier_for_request(request),
                category=category,
            )
        except Exception:
            # The audit never changes what is sent or refused.
            logger.warning("Computer Use decision audit failed", exc_info=True)

    async def _release_visible(self, request, *, session):
        runtime = session.visible_input
        if request.window_ref and runtime is not None and runtime.held:
            window = self._resolve_window(session, request.window_ref)
            if runtime.window_identity != (window.pid, window.window_id, window.process_instance_id):
                raise ComputerUsePolicyError(ComputerUseErrorCode.SCOPE_MISMATCH, "Release target differs from input lease")
        try:
            if runtime is None:
                released = True
            elif request.action is ComputerUseAction.RELEASE_INPUTS:
                released = runtime.release_all()
                released = runtime.close_guard_if_idle() and released
            elif request.action is ComputerUseAction.MOUSE_UP:
                released = runtime.release_mouse(request.mouse_button or "left")
            else:
                released = runtime.release_key(request.key)
        except Exception:
            released = False
        return result_envelope(action=request.action.value, status="dispatched" if released else "error",
            ok=released, summary="Released only session-owned input." if released else "Input release remains pending.",
            session=session, dispatch_state="complete" if released else "unknown",
            input_state={**(runtime.state() if runtime else {"held_count": 0}), "release_complete": released},
            observation_state="not_requested", effect_state="unverified")

    async def _visible_input(self, request, session, window, observation, element, *, before_event=None):
        if request.element_ref:
            # Visible element requests become coordinates from this bound snapshot.
            frame = observation.coordinate_frame
            origin_x = frame.get("origin_x", window.bounds["x"] + 1)
            origin_y = frame.get("origin_y", window.bounds["y"] + 1)
            request = replace(request, element_ref=None,
                x=round((element.frame["x"] + element.frame["width"] / 2 - origin_x) / frame.get("scale_x", 1)),
                y=round((element.frame["y"] + element.frame["height"] / 2 - origin_y) / frame.get("scale_y", 1)))
        if session.visible_input is None:
            session.visible_input = self._host_platform.new_visible_input_runtime()
        # The release supervisor runs and is in the ownership record before
        # any Down (crash recovery must see it exit before the host is free).
        refused = await self._publish_release_supervisor(session, request.action.value)
        if refused is not None:
            return refused
        generation = session.generation
        # Every compiled event is judged against the target's tier, including
        # what the session already holds (a click tier cannot drag or chord).
        grant = surface_tier_grant(window_surface(session, self._host, window), session.call_policy)
        self._audit_admitted_input(request, session, window, element, grant=grant)
        # Keys the session already holds (earlier key_down calls) join this
        # call's chords; the runtime judges them with the same rule. A focused
        # password edit follows allow_sensitive_field_input at every key Down.
        # Record an owned dialog's parent before input can destroy its HWND.
        # Measurement failure never grants a different post-action target.
        previous_owner = None
        try:
            previous_owner, _ = await asyncio.to_thread(self._host_platform.measure_owned_foreground, window)
        except Exception:
            pass
        result = await session.visible_input.execute(request, window, observation,
            lambda: session.cancelled or session.generation != generation or not session.indicator.is_active,
            tier=grant, system_key_combos=system_key_combos_allowed(session.call_policy),
            sensitive_field_input=sensitive_field_input_allowed(session.call_policy),
            **({'before_event':before_event} if before_event is not None else {}))
        cause = str(result.get("cause", ""))
        refusal = (
            ("app_tier", "An input event needs a higher tier than this target allows; nothing was sent.")
            if cause.startswith("app_tier")
            else _VISIBLE_POLICY_REFUSALS.get(cause)
        )
        if not result["ok"] and refusal is not None:
            error = ComputerUseErrorContract(
                code=ComputerUseErrorCode.POLICY_DENIED,
                message=refusal[1],
                retryable=False,
                details={"cause": refusal[0]},
            )
            decision_audit.record_refusal(
                action=request.action.value, error=error, config=session.call_policy,
                identity=window.identity, target_kind="window",
            )
            return error_envelope(
                action=request.action.value,
                status="error",
                session=session,
                error=error,
                dispatch_state=result.get("dispatch_state", "not_dispatched"),
                input_state=result.get("input_state", {}),
                observation_state="not_requested",
                effect_state="unverified",
            )
        fields = {name: result[name] for name in (
            "dispatch_state", "input_state", "effect_state", "sequence_results", "cursor_position") if name in result}
        fields["verification"] = {"backend_verified": False, "inserted_events": result.get("inserted_events", 0)}
        if not result["ok"]:
            stop = _GUARD_POLICY_STOPS.get(cause)
            if stop is not None:
                # A policy stop before an event: stable cause, not retryable.
                code, details, message, hint = stop
                error = ComputerUseErrorContract(
                    code=code, message=message, hint=hint, retryable=False, details=dict(details),
                )
                decision_audit.record_refusal(
                    action=request.action.value, error=error, config=session.call_policy,
                    identity=window.identity, target_kind="window",
                )
                fields["error"] = error.to_dict()
            else:
                # Nothing left the process: not_dispatched with zero inserted
                # events is a refusal, never a partial effect. Claiming a
                # possible effect here would send the caller hunting for a
                # change that cannot exist. This must not depend on one exact
                # cause string (a foreground refusal reports its own).
                nothing_dispatched = (
                    result.get("dispatch_state") == "not_dispatched"
                    and type(result.get("inserted_events")) is int
                    and result["inserted_events"] == 0
                )
                no_foreground_input = (
                    nothing_dispatched
                    and cause in {"target lost foreground", "SetForegroundWindow refused"}
                )
                if no_foreground_input:
                    message = "No requested input was dispatched because the exact target is not foreground."
                    hint = (
                        "Use list_windows to reconcile the current window or dialog, then activate_window on "
                        "the exact authorized target. Use its fresh observation for a new action; do not "
                        "automatically replay this sequence."
                    )
                elif nothing_dispatched and cause in {
                    "target window is minimized", "window_minimized",
                }:
                    # Same contract as the capture layer and the observation path:
                    # a minimized target is a repairable state with exactly one
                    # repair. A generic refusal hint sent the caller looking for
                    # a dead session instead of restoring the window.
                    message = "No requested input was dispatched because the exact target is minimized."
                    hint = (
                        "Use activate_window with this window_ref to restore the exact authorized window, "
                        "then use its fresh observation. Starting a new session does not restore the window."
                    )
                elif nothing_dispatched:
                    message = "No requested input was dispatched; the runtime refused before sending any event."
                    hint = (
                        "Nothing was sent, so no app effect needs reconciling. Use list_windows and a fresh "
                        "observation of the exact target before deciding whether to act again."
                    )
                else:
                    message = "Visible input stopped; do not replay the sequence."
                    hint = (
                        "Some input may already have taken effect or closed a dialog. Use list_windows and "
                        "observe the exact current window to reconcile; do not replay the input automatically."
                    )
                fields["error"] = ComputerUseErrorContract(
                    code=ComputerUseErrorCode.BACKEND_ERROR,
                    message=message,
                    hint=hint,
                    retryable=False, details={"cause": result.get("cause", "visible_input_failed")[:120]}).to_dict()
        observation_stage = "related_before_capture"
        try:
            window = await self._post_input_window(session, window, previous_owner=previous_owner)
            observation_stage = "initial_capture"
            capture_error = None
            try:
                after, public, segments, _ = await self._observe_internal(session, window)
            except Exception as exc:
                capture_error = exc
            # A native transition may also invalidate the first capture. The
            # one post-capture relation check must still run in that case.
            # Only a different, freshly admitted related HWND gets a capture;
            # never retry the failed target or replay any input.
            observation_stage = "related_after_capture"
            settled = await self._post_input_window(session, window, previous_owner=previous_owner)
            if settled.window_id != window.window_id:
                window = settled
                observation_stage = "related_capture"
                after, public, segments, _ = await self._observe_internal(session, window)
            elif capture_error is not None:
                observation_stage = "initial_capture"
                raise capture_error
            fields.update(observation=public, output_segments=segments, observation_state="fresh")
            fields["verification"]["after_observation_id"] = after.observation_id
        except Exception as exc:
            session.invalidate_observations()
            fields["observation_state"] = "unavailable"
            diagnostic = _observation_failure(observation_stage, exc)
            fields["verification"]["observation_failure"] = diagnostic
            logger.warning("Computer Use post-input observation unavailable stage=%s exception=%s cause=%s",
                           diagnostic["stage"], diagnostic["exception_class"], diagnostic["cause"])
            # Known completed input is never replayed because an app closed or UIA hung.
        if session.visible_input is not None:
            fields["input_state"] = {**fields.get("input_state", {}), **session.visible_input.state()}
            if session.visible_input.hold_failure:
                result["ok"] = False
                fields["input_state"]["interrupted"] = True
        current_window = session.windows.get(window.window_ref, window)
        return result_envelope(action=request.action.value, status="dispatched" if result["ok"] else "error",
            ok=result["ok"], session=session, target=public_target(current_window),
            summary="Visible input dispatch completed; verify the app effect." if result["ok"] else "Visible input stopped at first failure.",
            **fields)

    async def _post_input_window(self, session, window, *, previous_owner):
        """Observe an opened owned foreground dialog or its surviving parent.

        This is read-only reconciliation, not foreground selection or replay.
        Never substitute a same-PID sibling, driver active flag or title match.
        Discovery still applies grants/categories/elevation and fresh preflight.
        """
        # Measurement failure is not evidence of 'no related target'. Let the
        # caller preserve the bounded diagnostic without granting authority.
        _, related = await asyncio.to_thread(
            self._host_platform.measure_owned_foreground, window, previous_owner=previous_owner,
        )
        if related is None:
            return window
        app = session.apps.get(window.app_ref)
        if app is None or app.pid != window.pid:
            raise ComputerUseRuntimeError("Related foreground app identity unavailable")
        # The foreground HWND can precede WS_VISIBLE (observed on common Open
        # dialogs). Starting enumeration during that gap can return an empty
        # snapshot even after the dialog becomes visible. Settle this exact
        # native fact before the ONE discovery call; never retry discovery or
        # replay input, and impose no delay on already-visible windows.
        generation = session.generation
        deadline = time.monotonic() + 0.5
        while True:
            if (session.cancelled or session.generation != generation
                    or not session.indicator.is_active):
                raise ComputerUseRuntimeError("Related foreground settlement cancelled")
            visible = await asyncio.to_thread(
                self._host_platform.related_window_visible, window, related,
                previous_owner=previous_owner,
            )
            if (session.cancelled or session.generation != generation
                    or not session.indicator.is_active):
                raise ComputerUseRuntimeError("Related foreground settlement cancelled")
            if visible:
                break
            if time.monotonic() >= deadline:
                raise ComputerUseRuntimeError("Related foreground visibility did not settle")
            await asyncio.sleep(min(0.02, max(0, deadline - time.monotonic())))
        # The native relation supplies an exact HWND. The driver's broad UIA
        # enumeration may omit a common file dialog; use its existing exact
        # lookup, retaining the same measurement and policy filters.
        await self._refresh_windows(session, app=app, audit_action="observe", window_id=related)
        candidates = [item for item in session.windows.values()
                      if item.window_id == related and item.pid == window.pid
                      and item.process_instance_id == window.process_instance_id]
        if len(candidates) != 1:
            raise ComputerUseRuntimeError("Related foreground is unavailable or not permitted")
        candidate = await self._preflight_window(session, candidates[0], require_unchanged=False)
        _, current = await asyncio.to_thread(
            self._host_platform.measure_owned_foreground, window, previous_owner=previous_owner,
        )
        if current != candidate.window_id:
            raise ComputerUseRuntimeError("Related foreground changed during reconciliation")
        session.active_window_ref = candidate.window_ref
        return candidate

    async def _activate_window(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
    ) -> dict[str, Any]:
        window = self._resolve_window(session, request.window_ref)
        window = await self._preflight_window(
            session,
            window,
            require_unchanged=False,
        )
        assert_windows_computer_use_action_allowed(
            request,
            self._policy,
            config=session.call_policy,
            session=session_ref(session, self._host),
            window=window_ref(session, self._host, window),
            surface=window_surface(session, self._host, window),
            limits=self._limits,
        )
        self._require_visible_control(session)
        generation = session.generation
        cancelled = lambda: session.cancelled or session.generation != generation or not session.indicator.is_active
        restore = None
        if window.minimized:
            session.invalidate_observations()
            if session.visible_input is None:
                session.visible_input = self._host_platform.new_visible_input_runtime()
            restore = await session.visible_input.restore_minimized(window, cancelled)
            if not restore["ok"]:
                return self._activation_restore_failure(session, window, restore, restore.get("cause", "window_restore_unverified"))
            try:
                if cancelled():
                    raise RuntimeError("activation_cancelled_after_restore")
                # Restoration changes geometry; old screenshot authority is gone.
                # Reuse the original binding so replacement/security checks apply.
                window = await self._preflight_window(session, window, require_unchanged=False)
                self._require_visible_control(session)
                if cancelled() or window.minimized or not window.is_on_screen:
                    raise RuntimeError("restored_window_not_observable")
            except Exception as exc:
                return self._activation_restore_failure(session, window, restore, "restored_window_revalidation_failed", exc)
        try:
            if restore is not None:
                window, before = await self._observe_restored_activation(session, window, cancelled)
            else:
                before, _, _, _ = await self._observe_internal(session, window, preflight=False)
            if restore is not None and cancelled():
                raise RuntimeError("activation_cancelled_after_capture")
        except Exception as exc:
            if restore is not None:
                return self._activation_restore_failure(session, window, restore, "activation_observation_unavailable", exc)
            if session.cancel_reason == "runtime_timeout":
                return await self._runtime_timeout("activate_window", session)
            return backend_error(action="activate_window", session=session,
                outcome_unknown=False, cause="activation_observation_unavailable")
        if session.visible_input is None:
            session.visible_input = self._host_platform.new_visible_input_runtime()
        refused = await self._publish_release_supervisor(session, "activate_window")
        if refused is not None:
            if restore is not None and restore["restore_state"] == "complete":
                # Restoring the window already happened; no caption click did.
                refused = {**refused, "dispatch_state": "partial",
                           "verification": {**refused.get("verification", {}), "restore_state": "complete"}}
            return refused
        result = await session.visible_input.activate(window, before,
            lambda: session.cancelled or session.generation != generation or not session.indicator.is_active)
        fields = {name: result[name] for name in ("dispatch_state", "input_state", "effect_state")}
        fields["verification"] = {
            "backend_verified": result["foreground_verified"],
            "foreground_verified": result["foreground_verified"],
            "activation_method": result["activation_method"],
            "inserted_events": result["inserted_events"],
        }
        if "activation_stage" in result:
            fields["verification"]["activation_stage"] = result["activation_stage"]
        if restore is not None:
            fields["verification"]["restore_state"] = restore["restore_state"]
            if fields["dispatch_state"] == "not_dispatched" and restore["restore_state"] == "complete":
                fields["dispatch_state"] = "partial"
        if not result["ok"]:
            cause = str(result.get("cause", "activation_unverified"))[:120]
            stop = _ACTIVATION_GUARD_STOPS.get(cause)
            if stop is not None:
                code, retryable, message, hint = stop
                fields["error"] = ComputerUseErrorContract(
                    code=code, message=message, hint=hint,
                    retryable=retryable, details={"cause": cause},
                ).to_dict()
            else:
                fields["error"] = ComputerUseErrorContract(
                    code=ComputerUseErrorCode.BACKEND_ERROR,
                    message="Window selection was not verified; do not replay the activation.",
                    hint=("The guard could not measure the target, so nothing was dispatched. Use list_windows "
                          "and a fresh observation of the exact target before selecting it again."),
                    retryable=False, details={"cause": cause},
                ).to_dict()
        try:
            observation, public, segments, _ = await self._observe_internal(session, window)
            fields.update(observation=public, output_segments=segments, observation_state="fresh")
            fields["verification"].update(fresh_observation=True, after_observation_id=observation.observation_id)
        except Exception:
            session.invalidate_observations()
            fields["observation_state"] = "unavailable"
            fields["verification"]["fresh_observation"] = False
        if restore is not None and (fields["observation_state"] != "fresh" or cancelled()):
            result = {**result, "ok": False}
            fields["error"] = ComputerUseErrorContract(
                code=ComputerUseErrorCode.BACKEND_ERROR,
                message="Restored window selection lacks current observation; do not replay.", retryable=False,
                details={"cause": "restored_activation_observation_unavailable"}).to_dict()
        current_window = session.windows.get(window.window_ref, window)
        session.active_window_ref = current_window.window_ref
        return result_envelope(
            action="activate_window",
            status="verified" if result["ok"] else "error",
            ok=result["ok"],
            summary="Selected window foreground verified." if result["ok"] else "Window selection was not verified.",
            session=session,
            target=public_target(current_window),
            **fields,
        )

    async def _observe_restored_activation(self, session, window, cancelled):
        """At most three read-only captures after ONE verified restore, no input.

        A 5-second admission window starts at the first geometry rejection.
        It bounds additional attempts, not an already-running adapter RPC
        (which retains its own timeout/cleanup).
        Every capture still must pass all normal geometry and policy guards.
        """
        from .authority_discovery import ObservationBoundsChanged
        from .observation_capture import ObservationGeometryUnsettled

        deadline = None
        for attempt in range(3):
            if cancelled():
                raise RuntimeError("activation_cancelled_during_settlement")
            self._require_visible_control(session)
            try:
                before, _, _, _ = await self._observe_internal(session, window, preflight=False)
                if cancelled():
                    raise RuntimeError("activation_cancelled_after_capture")
                return window, before
            except (ObservationGeometryUnsettled, ObservationBoundsChanged):
                session.invalidate_observations()
                if deadline is None:
                    deadline = time.monotonic() + 5.0
                if cancelled() or attempt == 2 or time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.1)
                if cancelled() or time.monotonic() >= deadline:
                    raise
                # Never repair an arbitrary stale/policy denial. Retain the
                # original instance and all non-geometry metadata across reads.
                current = await self._preflight_window(session, window, require_unchanged=False)
                if time.monotonic() >= deadline:
                    raise
                if cancelled():
                    raise RuntimeError("activation_cancelled_during_settlement")
                if replace(current, bounds=window.bounds) != window:
                    raise ComputerUsePolicyError(ComputerUseErrorCode.STALE_OBSERVATION,
                        "Restored target changed beyond geometry; rediscover before input.")
                self._require_visible_control(session)
                window = current

    @staticmethod
    def _activation_restore_failure(session, window, restore, cause, exception=None):
        details = {"cause": cause[:120]}
        if exception is not None:
            # Public diagnostics are bounded categories, never raw backend text.
            details["failure_type"] = type(exception).__name__[:80]
            details["failure_cause"] = str(getattr(exception, "cause",
                getattr(getattr(exception, "error", None), "code", "observation_failure")))[:120]
            logger.warning("Restored activation failed session=%s window=%s cause=%s",
                session.public_session_id, window.window_ref, details, exc_info=True)
        session.invalidate_observations()
        return result_envelope(
            action="activate_window", status="error", ok=False, session=session,
            target=public_target(window), summary="Window restore/selection was not verified; do not replay.",
            dispatch_state="partial" if restore["restore_state"] == "complete" else restore["dispatch_state"],
            input_state=restore["input_state"], observation_state="unavailable", effect_state="unverified",
            verification={"backend_verified": False, "foreground_verified": False,
                "restore_state": restore["restore_state"], "inserted_events": 0},
            error=ComputerUseErrorContract(code=ComputerUseErrorCode.BACKEND_ERROR,
                message="Window restore/selection was not verified; do not replay.", retryable=False,
                details=details).to_dict(),
        )

    async def _wait(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
    ) -> dict[str, Any]:
        window, observation, _ = await self._resolve_input_authority(
            request,
            session=session,
        )
        duration_ms = request.duration_ms or 1_000
        event = self._cancel_events[session.public_session_id]
        try:
            await asyncio.wait_for(event.wait(), timeout=duration_ms / 1000)
        except TimeoutError:
            pass
        if session.cancelled or event.is_set():
            return self._cancelled_during_action("wait", session)
        try:
            after, public, segments, driver = await self._observe_internal(
                session,
                window,
            )
        except Exception:
            if session.cancelled:
                return self._cancelled_during_action("wait", session)
            session.invalidate_observations()
            return backend_error(
                action="wait",
                session=session,
                outcome_unknown=False,
                cause="refresh_failed",
            )
        current_window = session.windows.get(window.window_ref, window)
        return result_envelope(
            action="wait",
            status="observed",
            ok=True,
            summary="Waited and captured a fresh window observation.",
            session=session,
            target=public_target(current_window),
            observation=public,
            output_segments=segments,
            driver=driver_summary(driver),
            verification={
                "fresh": True,
                "before_observation_id": observation.observation_id,
                "after_observation_id": after.observation_id,
            },
        )

    async def _resolve_input_authority(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
    ) -> tuple[WindowBinding, ObservationBinding, ElementBinding | None]:
        """Resolve and admit one input's target.

        ``session.call_policy`` is this call's COMPUTER_USE_CONFIG snapshot:
        the target's measured categories and tier, every sequence child's
        required tier, ``allow_sensitive_field_input`` (platform-reported
        secure fields) and the request's key chords (host-classified,
        ``allow_system_key_combos``) are judged here - for visible,
        background and the foreground fallback alike; no snapshot grants
        nothing configurable.
        """
        policy_config = session.call_policy
        key_chords = self._host_platform.classify_key_chord
        had_window_catalog = bool(session.windows)
        window = await self._resolve_action_window(session, request.window_ref)
        observation_id = request.observation_id or session.latest_observation_by_window.get(
            window.window_ref
        )
        observation = session.observations.get(str(observation_id or ""))
        should_refresh_implicit = (
            request.observation_id is None
            and request.element_ref is None
            and (
                observation is None
                or observation.age_seconds() * 1000 > self._limits.max_snapshot_age_ms
            )
        )
        if should_refresh_implicit:
            # Cached titles can change after navigation/save even when input
            # completed. Refresh this exact instance before the new capture;
            # explicit stale observations are still rejected, never repaired.
            if had_window_catalog:
                window = await self._preflight_window(session, window, require_unchanged=False)
            observation, _, _, _ = await self._observe_internal(
                session,
                window,
                preflight=False,
            )
        if (
            observation is None
            or session.latest_observation_by_window.get(window.window_ref) != observation.observation_id
        ):
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.STALE_OBSERVATION,
                "The observation is not the latest authority for this window.",
            )
        window = self._assert_local_window_target(session, window)
        element = observation.elements.get(str(request.element_ref)) if request.element_ref else None
        if request.element_ref and element is None:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.STALE_OBSERVATION,
                "The element_ref does not belong to the current observation.",
            )
        coordinate_element = self._protected_element_at_point(request, observation, window)
        if coordinate_element is not None:
            element = coordinate_element
        scope = session_ref(session, self._host)
        surface = (
            element_surface(session, self._host, window, element)
            if element is not None
            else window_surface(session, self._host, window)
        )
        assert_windows_computer_use_action_allowed(
            request,
            self._policy,
            config=policy_config,
            session=scope,
            window=window_ref(session, self._host, window),
            observation=observation_contract(
                session,
                self._host,
                window,
                observation,
            ),
            surface=surface,
            limits=self._limits,
            key_chords=key_chords,
        )
        if request.action.value == "sequence":
            for child in request.steps:
                protected = self._protected_element_at_point(child, observation, window)
                if protected is not None:
                    assert_windows_computer_use_action_allowed(child, self._policy,
                        config=policy_config,
                        session=scope, window=window_ref(session, self._host, window),
                        observation=observation_contract(session, self._host, window, observation),
                        surface=element_surface(session, self._host, window, protected), limits=self._limits,
                        key_chords=key_chords)
        return window, observation, element

    async def _refresh_after_action(
        self,
        *,
        public_action: str,
        session: ComputerUseSession,
        window: WindowBinding,
        before_observation: ObservationBinding,
        driver_result: NormalizedRuntimeResult,
        element: ElementBinding | None,
        original_action: str | None = None,
        request: ComputerUseActionRequest | None = None,
        driver_tool: str | None = None,
        driver_arguments: dict[str, Any] | None = None,

        foreground_fallback: bool = False,
    ) -> dict[str, Any]:
        try:
            after, public, segments, observation_driver = await self._observe_internal(
                session,
                window,
            )
        except Exception:
            if session.cancelled:
                return self._cancelled_during_action(public_action, session)
            session.invalidate_observations()
            return result_envelope(
                action=public_action, status="dispatched", ok=True,
                summary="Input dispatch completed; post-action observation is unavailable. Observe again to verify the effect; do not replay input.",
                session=session, target=public_target(window),
                driver=driver_summary(driver_result), dispatch_state="complete",
                observation_state="unavailable", effect_state="unverified",
                verification={"backend_verified": backend_verified(driver_result),
                    "fresh_observation": False,
                    "before_observation_id": before_observation.observation_id},
            )
        if session.cancelled:
            return self._cancelled_during_action(public_action, session)
        verified = backend_verified(driver_result)
        current_window = session.windows.get(window.window_ref, window)
        session.active_window_ref = current_window.window_ref
        verification = {
            "backend_verified": verified,
            "dispatch_state": "complete",
            "effect_state": "backend_verified" if verified else "unverified",
            "fresh_observation": True,
            "before_observation_id": before_observation.observation_id,
            "after_observation_id": after.observation_id,
        }

        if foreground_fallback:
            verification["foreground_fallback"] = True
        if original_action:
            verification["original_action"] = original_action
        if element is not None:
            verification["element_ref"] = element.element_ref
        return result_envelope(
            action=public_action,
            status="verified" if verified else "dispatched",
            ok=True,
            summary=(
                "The backend verified the action and KAIT captured fresh state."
                if verified
                else "The action was dispatched and KAIT captured fresh state; its effect is not claimed as verified."
            ),
            session=session,
            target=public_target(current_window),
            observation=public,
            output_segments=segments,
            driver={
                **driver_summary(driver_result),
                "observation_tool": observation_driver.tool_name,
            },
            verification=verification,
        )

    @staticmethod
    def _protected_element_at_point(
        request: ComputerUseActionRequest,
        observation: ObservationBinding,
        window: WindowBinding | None = None,
    ) -> ElementBinding | None:
        frame = observation.coordinate_frame
        origin_x = frame.get("origin_x", window.bounds["x"] + 1 if window else 0)
        origin_y = frame.get("origin_y", window.bounds["y"] + 1 if window else 0)
        points = [(request.x, request.y), (request.from_x, request.from_y), (request.to_x, request.to_y)]
        points += [(p["x"], p["y"]) for p in request.path]
        points = [(origin_x+x*frame.get("scale_x", 1), origin_y+y*frame.get("scale_y", 1))
                  for x, y in points if x is not None and y is not None]
        for element in observation.elements.values():
            frame = element.frame
            if not element.secure_field or not all(name in frame for name in ("x", "y", "width", "height")):
                continue
            if (
                any(frame["x"] <= x < frame["x"] + frame["width"]
                    and frame["y"] <= y < frame["y"] + frame["height"] for x, y in points)
            ):
                return element
        return None

    @staticmethod
    def _cancelled_during_action(
        action: str,
        session: ComputerUseSession,
    ) -> dict[str, Any]:
        return result_envelope(
            action=action,
            status="cancelled",
            ok=False,
            summary="Physical Esc or cancellation stopped Windows Computer Use.",
            session=session,
            error=ComputerUseErrorContract(
                code=ComputerUseErrorCode.STOPPED,
                message="Windows Computer Use was cancelled during the action.",
                retryable=False,
            ).to_dict(),
        )


__all__ = ["ComputerUseInputMixin"]
