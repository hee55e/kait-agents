"""Discovery, launch, observation, and target revalidation for the authority."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import ntpath
import os
import time
from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kait_os_main.contracts.computer_use.errors import (
    ComputerUseContractError,
    ComputerUseErrorCode,
    ComputerUseErrorContract,
    ComputerUsePolicyError,
)

from . import decision_audit, read_timing
from . import grants as access_grants
from .authority_results import (
    driver_summary,
    error_envelope,
    public_target,
    result_envelope,
)
from .code_runtime import app_discovery_script_deadline
from .contract_projection import (
    app_descriptor,
    observation_contract,
    session_ref,
    window_ref,
    window_surface,
)
from .observation_projection import (
    bind_apps, bind_observation, bind_windows, _validated_screenshot,
    _instance_identity,
)
from .observation_capture import (
    CaptureFrameAmbiguous, ObservationGeometryUnsettled, store_observation_image,
    resolve_cua_capture_frame,
)
from .policy import (
    assert_launch_command_allowed,
    assert_windows_computer_use_action_allowed,
    assert_windows_computer_use_app_allowed,
    assert_windows_computer_use_surface_allowed,
)
from .runtime_adapters import CuaDriverMCPAdapter, NormalizedRuntimeResult, ComputerUseRuntimeError
from .session_state import (
    AppBinding,
    ComputerUseSession,
    MeasuredIdentity,
    ObservationBinding,
    WindowBinding,
)
from .windows_desktop_guard import WindowsDesktopGuardError

logger = logging.getLogger(__name__)

# Cua Driver reclaims an idle named session after five minutes, and KAIT's MCP
# manager has the same default process TTL. Refresh with enough margin that
# discovery-only work cannot leave live refs backed by either expired layer.
_DRIVER_SESSION_KEEPALIVE_SECONDS = 240.0
# Leave time for the nested gate to return the typed failure to the script.
_SCRIPT_APP_DISCOVERY_MAX_SECONDS = 10.0
_SCRIPT_APP_DISCOVERY_RETURN_MARGIN_SECONDS = 0.25
# Keep a strong reference to a read that is settling after its caller timed out.
_settling_catalog_reads: set[asyncio.Task[NormalizedRuntimeResult]] = set()


async def _catalog_read(session: ComputerUseSession, name: str, arguments: dict[str, Any], *,
                        bounded: bool) -> NormalizedRuntimeResult:
    if not bounded:
        return await session.adapter.call_tool(name, arguments)
    # MCP stdio reads run in an executor. Cancelling the RPC await early can
    # release its I/O lock while the original worker still owns stdout. Shield
    # only the transport read; it has its own timeout and cannot bind refs.
    task = asyncio.create_task(session.adapter.call_tool(name, arguments))
    _settling_catalog_reads.add(task)

    def settled(done: asyncio.Task[NormalizedRuntimeResult]) -> None:
        _settling_catalog_reads.discard(done)
        if not done.cancelled():
            done.exception()  # Retrieve errors even when the caller has left.

    task.add_done_callback(settled)
    return await asyncio.shield(task)
# The session watchdog (idle end, orphaned stop) wakes at the idle deadline and
# at least this often. Bound at import so a test (or anything else) patching
# ``asyncio.sleep`` for other code never drives it by accident.
_SESSION_WATCHDOG_MAX_SLEEP_SECONDS = 60.0
_watchdog_sleep = asyncio.sleep

_LAUNCH_DISCOVERY_ATTEMPTS = 12
_LAUNCH_DISCOVERY_DELAY_SECONDS = 0.25



class ObservationBoundsChanged(ComputerUsePolicyError):
    """Strict observation refusal with a geometry-only, revalidated target."""

    cause = "observation_bounds_changed"

    def __init__(self) -> None:
        super().__init__(ComputerUseErrorCode.STALE_OBSERVATION,
            "The target window changed after the observation.")


def _review_executable_path(value: str) -> str:
    if not isinstance(value, str):
        raise ComputerUseContractError(
            ComputerUseErrorCode.INVALID_INPUT,
            "executable_path must be a Windows executable path.",
            field_name="executable_path",
        )
    raw = value.strip()
    expanded = os.path.expandvars(raw)
    if (
        not raw
        or raw != raw.strip('"')
        or ntpath.splitdrive(expanded)[0] == ""
        or not ntpath.isabs(expanded)
        or ntpath.splitext(expanded)[1].casefold() != ".exe"
        or not os.path.isfile(expanded)
    ):
        raise ComputerUseContractError(
            ComputerUseErrorCode.INVALID_INPUT,
            "executable_path must identify an existing absolute Windows .exe file.",
            field_name="executable_path",
        )
    return os.path.realpath(expanded)


def _executable_digest(path: str) -> str:
    """Read-only proposal identity, not execution or an executable allowlist."""
    with open(path, "rb") as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def _same_executable_path(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return ntpath.normcase(ntpath.normpath(left)) == ntpath.normcase(ntpath.normpath(right))


def _public_app(app: AppBinding, session: ComputerUseSession) -> dict[str, Any]:
    """One public app entry; request_access copies only its access fields."""
    return access_grants.public_app_entry(app, session)


def _measured_window(window: WindowBinding, identity: MeasuredIdentity) -> WindowBinding:
    """The binding with the host's own measurement; the class is the measured one."""
    return replace(window, window_class=identity.surface_class, identity=identity)


def _identity_changed(current: WindowBinding, previous: WindowBinding) -> bool:
    """A measured-identity change; an unmeasured class never matches (None != None)."""
    if current.window_class is None or previous.window_class is None:
        return True
    if current.window_class != previous.window_class:
        return True
    if current.identity is None or previous.identity is None:
        return True
    return current.identity.decision_key() != previous.identity.decision_key()


if TYPE_CHECKING:
    from kait_os_main.contracts.computer_use.models import ComputerUseActionRequest


class ComputerUseDiscoveryMixin:
    """Methods mixed into :class:`DesktopComputerUseAuthority`."""

    async def _driver_refresh_failure(
        self,
        session: ComputerUseSession,
        *,
        action: str,
        cancel_reason: str,
        cause: str | None = None,
        result: NormalizedRuntimeResult | None = None,
    ) -> dict[str, object]:
        self._mark_cancelled(session, cancel_reason)
        cleanup_complete = await self._force_close(session)
        restart_required = cancel_reason in {
            "driver_session_refresh_failed",
            "driver_session_refresh_timeout",
        }
        message = (
            "The Windows Computer Use driver session refresh timed out."
            if cancel_reason == "driver_session_refresh_timeout"
            else "The Windows Computer Use driver session changed capture scope unexpectedly."
            if cancel_reason == "driver_session_scope_changed"
            else "The Windows Computer Use driver session could not be refreshed."
        )
        hint = (
            "Native cleanup is pending. Retry cancel or end before starting a new session."
            if restart_required and not cleanup_complete
            else "Start a new Computer Use session; no input was sent."
            if restart_required
            else "Refresh list_windows and retry with a current window_ref; no input was sent."
        )
        return error_envelope(
            action=action,
            status="error",
            session=session,
            error=ComputerUseErrorContract(
                code=ComputerUseErrorCode.BACKEND_ERROR,
                message=message,
                hint=hint,
                retryable=cleanup_complete,
                details={"cause": cause or cancel_reason},
            ),
            driver=driver_summary(result) if result is not None else None,
            verification={"cleanup_complete": cleanup_complete},
        )

    async def _refresh_driver_session_if_due(
        self,
        session: ComputerUseSession,
        *,
        action: str,
        force: bool = False,
    ) -> dict[str, object] | None:
        idle_seconds = max(
            0.0,
            time.monotonic() - session.driver_session_touched_monotonic,
        )
        if not force and idle_seconds < _DRIVER_SESSION_KEEPALIVE_SECONDS:
            return None
        try:
            refreshed = await session.adapter.call_tool(
                "start_session",
                {
                    "session": session.driver_session_id,
                    "capture_scope": "window",
                },
            )
        except Exception:
            logger.exception(
                "Cua Driver session keepalive failed before action %s",
                action,
            )
            return await self._driver_refresh_failure(
                session,
                action=action,
                cancel_reason="driver_session_refresh_exception",
            )
        if refreshed.is_error:
            code = refreshed.structured_content.get("code")
            cause = (
                f"driver_session_refresh:{code}"
                if isinstance(code, str) and code
                else "driver_session_refresh_failed"
            )
            timed_out = code == "outcome_unknown"
            return await self._driver_refresh_failure(
                session,
                action=action,
                cancel_reason=(
                    "driver_session_refresh_timeout"
                    if timed_out
                    else "driver_session_refresh_failed"
                ),
                cause=cause,
                result=refreshed,
            )
        if refreshed.structured_content.get("effective_scope") not in {None, "window"}:
            return await self._driver_refresh_failure(
                session,
                action=action,
                cancel_reason="driver_session_scope_changed",
                result=refreshed,
            )
        session.touch_driver_session()
        return None

    def _start_driver_keepalive(self, session: ComputerUseSession) -> None:
        if not isinstance(session.adapter, CuaDriverMCPAdapter):
            return
        current = self._driver_keepalive_tasks.pop(session.public_session_id, None)
        if current is not None:
            current.cancel()
        self._driver_keepalive_tasks[session.public_session_id] = asyncio.create_task(
            self._driver_keepalive_loop(session),
            name=f"computer-use-keepalive:{session.public_session_id}",
        )

    async def _stop_driver_keepalive(self, session: ComputerUseSession) -> None:
        task = self._driver_keepalive_tasks.pop(session.public_session_id, None)
        if task is None or task is asyncio.current_task():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def _watchdog_sleep_seconds(session: ComputerUseSession) -> float:
        """Sleep until the idle deadline, at most the watchdog period."""
        timeout = session.idle_timeout_seconds
        if timeout is None:
            return _SESSION_WATCHDOG_MAX_SLEEP_SECONDS
        remaining = float(timeout) - session.idle_seconds()
        return max(1.0, min(_SESSION_WATCHDOG_MAX_SLEEP_SECONDS, remaining))

    def _start_session_watchdog(self, session: ComputerUseSession) -> None:
        current = self._session_watchdog_tasks.pop(session.public_session_id, None)
        if current is not None:
            current.cancel()
        self._session_watchdog_tasks[session.public_session_id] = asyncio.create_task(
            self._session_watchdog_loop(session),
            name=f"computer-use-watchdog:{session.public_session_id}",
        )

    async def _stop_session_watchdog(self, session: ComputerUseSession) -> None:
        task = self._session_watchdog_tasks.pop(session.public_session_id, None)
        if task is None or task is asyncio.current_task():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _session_watchdog_loop(self, session: ComputerUseSession) -> None:
        """Backend-independent end-of-life owner for one session.

        Runs for every backend (not only the Cua keepalive), so neither an
        abnormal keepalive exit nor a non-Cua backend can disable it:

        * idle end: no admitted action for ``idle_timeout_seconds`` ends the
          session with the same full cleanup as ``end``;
        * orphaned stop: a session a stop already signalled (cancelled) that
          nothing cleaned up is closed on the physical-Esc path instead of
          lingering half-stopped.

        It reads without the user lock and takes the lock only to act, so a
        long in-flight action is never interrupted by an idle check.
        """
        try:
            while True:
                await _watchdog_sleep(self._watchdog_sleep_seconds(session))
                if self._sessions.get(session.user_id) is not session:
                    return
                if not self._session_needs_watchdog_action(session):
                    continue
                lock = self._locks.setdefault(session.user_id, asyncio.Lock())
                async with lock:
                    if self._sessions.get(session.user_id) is not session:
                        return
                    if not session.active or session.cancelled:
                        if session.cleanup_complete is not True:
                            await self._force_close(session)
                        return
                    if self._session_is_idle(session):
                        # Nothing used the session for the configured time, so
                        # it must not keep the host. Same cleanup as end.
                        self._mark_cancelled(session, "idle_timeout")
                        ended = await self._cleanup(session, graceful=True, remove=True)
                        logger.info(
                            "Computer Use session %s ended after %ss idle (cleanup_complete=%s)",
                            session.public_session_id,
                            session.idle_timeout_seconds,
                            ended,
                        )
                        return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Computer Use session watchdog crashed for session %s",
                session.public_session_id,
            )
            if self._sessions.get(session.user_id) is session:
                self._mark_cancelled(session, "session_watchdog_exception")
                await self._force_close(session)

    @staticmethod
    def _session_is_idle(session: ComputerUseSession) -> bool:
        return (
            session.idle_timeout_seconds is not None
            and session.idle_seconds() >= session.idle_timeout_seconds
        )

    @classmethod
    def _session_needs_watchdog_action(cls, session: ComputerUseSession) -> bool:
        if not session.active or session.cancelled:
            return session.cleanup_complete is not True
        return cls._session_is_idle(session)

    async def _driver_keepalive_loop(self, session: ComputerUseSession) -> None:
        # Cua driver refresh only. Ending a session (idle end, an orphaned
        # stop) belongs to the backend-independent session watchdog.
        try:
            while True:
                await asyncio.sleep(_DRIVER_SESSION_KEEPALIVE_SECONDS)
                lock = self._locks.setdefault(session.user_id, asyncio.Lock())
                async with lock:
                    if (
                        self._sessions.get(session.user_id) is not session
                        or not session.active
                        or session.cancelled
                    ):
                        return
                    refresh_error = await self._refresh_driver_session_if_due(
                        session,
                        action="keepalive",
                        force=True,
                    )
                    if refresh_error is not None:
                        logger.warning(
                            "Cua Driver periodic keepalive ended session %s: %s",
                            session.public_session_id,
                            refresh_error.get("summary"),
                        )
                        return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Cua Driver periodic keepalive crashed for session %s",
                session.public_session_id,
            )
            if self._sessions.get(session.user_id) is session:
                self._mark_cancelled(session, "driver_keepalive_exception")
                await self._force_close(session)

    async def _list_apps(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
    ) -> dict[str, Any]:
        assert_windows_computer_use_action_allowed(
            request,
            self._policy,
            config=session.call_policy,
            limits=self._limits,
        )
        script_deadline = app_discovery_script_deadline.get()
        if script_deadline is None:
            apps = await self._refresh_apps(
                session, cache=self._host_platform.new_measurement_cache(), audit_action="list_apps",
            )
        else:
            loop = asyncio.get_running_loop()
            deadline = min(script_deadline - _SCRIPT_APP_DISCOVERY_RETURN_MARGIN_SECONDS,
                           loop.time() + _SCRIPT_APP_DISCOVERY_MAX_SECONDS)
            # bind_apps/bind_windows revoke refs before host measurement awaits.
            # Stage those writes in private maps so a cancelled refresh leaves
            # the last complete catalog and its dependent refs untouched.
            staged = replace(session, apps={}, windows={}, observations={}, latest_observation_by_window={})
            try:
                if loop.time() >= deadline:
                    raise TimeoutError
                async with asyncio.timeout_at(deadline):
                    apps = await self._refresh_apps(
                        session, cache=self._host_platform.new_measurement_cache(),
                        audit_action="list_apps", staged=staged,
                    )
                # Also reject late completion if an awaitable suppressed the
                # cancellation or synchronous work delayed the timer callback.
                if loop.time() >= deadline:
                    raise TimeoutError
            except TimeoutError:
                return error_envelope(action="list_apps", session=session, error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.BACKEND_ERROR,
                    message="App discovery timed out; no new catalog was published.",
                    details={"cause": "app_discovery_timeout"},
                ))
            # The authority still holds its user lock; publish without awaiting.
            session.apps = staged.apps
            session.app_discovery_generation = staged.app_discovery_generation
            session.window_discovery_generation = staged.window_discovery_generation
            session.windows.clear()
            session.active_window_ref = staged.active_window_ref
            session.invalidate_observations()
        total = len(apps)
        query = (request.query or "").strip().casefold()
        if query:
            # Search only entries already admitted by host measurement/policy.
            # Store display names can remain ms-resource tokens; the measured
            # AUMID still identifies them without adding public grant fields.
            apps = [app for app in apps if any(
                query in str(app.get(field) or "").casefold()
                for field in ("name", "display_name", "image_path")
            ) or (
                (binding := session.apps.get(app["app_ref"])) is not None
                and binding.identity is not None
                and query in str(binding.identity.app_id or "").casefold()
            )]
        summary = (
            f"Matched {len(apps)} of {total} allowed catalog applications for {query!r}. "
            "For a running app use list_windows; "
            "launch with app_ref only when a new instance is intended. "
            "An empty match does not prove the application is not installed."
            if query else
            f"Listed {total} allowed Windows applications. "
            "For a specific program or a shortened result, use list_apps(query='app name'); "
            "request_access then launch(app_ref) can open an installed app that is not running."
        )
        summary += (
            " For request_access.apps, copy only app_ref, display_name, category, tier, "
            "has_launch_args and image_path (only when present) from each selected latest "
            "list_apps entry, preserving their values. Do not copy the whole entry or "
            "discovery/status fields (name, running, active, launchable, grantable, granted)."
        )
        # Static first-party policy guidance, NOT a hidden-catalog lookup.
        # Identical with/without an installed/running launcher; never disclose
        # protected identities, counts, paths or grantable references.
        if query in {"kait", "kait launcher", "kait.launcher", "kait.launcher.exe"}:
            summary += (
                " Protected KAIT control UI is excluded from this catalog and cannot be controlled "
                "through Computer Use. This policy notice applies whether or not it is installed "
                "or running; it does not confirm application presence."
            )
        return result_envelope(
            action="list_apps",
            status="listed",
            ok=True,
            summary=summary,
            session=session,
            apps=apps,
        )

    async def _measure_apps(
        self,
        session: ComputerUseSession,
        *,
        only_unmeasured: bool = False,
        cache: Any = None,
    ) -> None:
        """Replace app bindings with the host's own measurement (off the loop).

        ``cache`` is one discovery pass's measurement cache (None: measure
        everything now)."""
        pending = [
            app for app in session.apps.values()
            if not only_unmeasured or app.identity is None
        ]
        if not pending:
            return
        host = self._host_platform
        measured = await asyncio.to_thread(
            lambda: [replace(app, identity=host.classify_app(app, thorough=True, cache=cache)) for app in pending]
        )
        for app in measured:
            if session.apps.get(app.app_ref) is not None:
                session.apps[app.app_ref] = app

    async def _scope_hosted_apps(self, session, bindings, *, cache=None):
        """Scope a measured package to its exact HWND, hosted or directly owned."""
        scoped = []
        for binding in bindings:
            identity = binding.identity
            if (identity is None or (len(identity.hosted_pids) != 1
                    and (identity.hosted_pids or identity.surface_class == "ApplicationFrameWindow"))
                    or not identity.app_id or "!" not in identity.app_id
                    or "aumid:" + identity.app_id.casefold() not in identity.grant_keys):
                scoped.append(binding)
                continue
            token = {"aumid": identity.app_id}
            # Display comes from an exact measured AUMID catalog match only;
            # it never establishes association, permissions or native ownership.
            catalog = next((a for a in session.apps.values() if a.pid == 0
                            and a.identity is not None and a.identity.app_id is not None
                            and a.identity.app_id.casefold() == identity.app_id.casefold()), None)
            display_name = catalog.name if catalog is not None else binding.app_name
            ref = session.issue_app_ref(name=display_name, pid=binding.pid,
                process_instance_id=binding.process_instance_id, launch_identity=token,
                frame_window_id=binding.window_id)
            app = AppBinding(app_ref=ref, name=display_name, process_name=binding.process_name,
                pid=binding.pid, running=True, active=False, launch_identity=token,
                discovery_generation=session.app_discovery_generation,
                process_instance_id=binding.process_instance_id, frame_window_id=binding.window_id)
            # Remeasure rather than carry a previously captured identity into an app grant.
            app = replace(app, identity=await asyncio.to_thread(
                self._host_platform.classify_app, app, thorough=True, cache=cache))
            try:
                assert_windows_computer_use_app_allowed(
                    app_descriptor(session, self._host, app), self._policy,
                    session=session_ref(session, self._host), expected_ref=ref,
                    config=session.call_policy, required_tier="read", require_grant=False)
            except ComputerUsePolicyError:
                scoped.append(binding)
                continue
            session.apps[ref] = app
            scoped.append(replace(binding, app_ref=ref))
        return scoped

    async def _refresh_apps(
        self,
        session: ComputerUseSession,
        *,
        cache: Any = None,
        audit_action: str | None = None,
        staged: ComputerUseSession | None = None,
    ) -> list[dict[str, Any]]:
        """Discover, measure and filter apps. ``audit_action`` names the call
        whose withheld-apps summary is audited (None inside launch polling)."""
        with read_timing.read_stage("native_list_apps"):
            result = await _catalog_read(session, "list_apps", {}, bounded=staged is not None)
        await self._require_backend_success(session, result, "app discovery")
        live_session = session
        if staged is not None:
            session = staged
        projected = bind_apps(session, result)
        with read_timing.read_stage("app_classification"):
            await self._measure_apps(session, cache=cache)
        # The native app catalog can omit packaged running processes entirely.
        # Read ordinary window discovery only when a package catalog exists;
        # native measurement, not launch-response PID/title, supplies attribution.
        if any(isinstance((a.launch_identity or {}).get("aumid"), str) for a in session.apps.values()):
            with read_timing.read_stage("native_list_windows"):
                window_result = await _catalog_read(
                    session, "list_windows", {"on_screen_only": False}, bounded=staged is not None,
                )
            await self._require_backend_success(live_session, window_result, "packaged app discovery")
            bindings, _ = bind_windows(session, window_result)
            with read_timing.read_stage("window_classification"):
                measured = [replace(b, identity=await asyncio.to_thread(
                    self._host_platform.classify_window, b, cache=cache)) for b in bindings]
            with read_timing.read_stage("package_scoping"):
                scoped = await self._scope_hosted_apps(session, measured, cache=cache)
            projected.extend({"app_ref": b.app_ref} for b in scoped
                             if b.app_ref in session.apps and session.apps[b.app_ref].frame_window_id is not None)
        allowed: list[dict[str, Any]] = []
        allowed_refs: set[str] = set()
        withheld: Counter[str] = Counter()
        withheld_categories: set[str] = set()
        scope = session_ref(session, self._host)
        for public in projected:
            app_ref = public.get("app_ref")
            app = session.apps.get(str(app_ref))
            if app is None:
                continue
            try:
                # An app is offered only when it could be read at least:
                # mandatory, unmeasured, elevated and deny-tier apps are not.
                # A listing needs no grant: it is what request_access proposes.
                assert_windows_computer_use_app_allowed(
                    app_descriptor(session, self._host, app),
                    self._policy,
                    session=scope,
                    expected_ref=app.app_ref,
                    config=session.call_policy,
                    required_tier="read",
                    require_grant=False,
                )
            except ComputerUsePolicyError as refused:
                withheld[decision_audit.decision_source(refused.error)] += 1
                withheld_categories.update(app.identity.categories if app.identity else ())
                continue
            allowed.append(_public_app(app, session))
            allowed_refs.add(app.app_ref)
        if audit_action is not None:
            decision_audit.record_withheld(
                action=audit_action, offered=len(allowed), withheld=withheld,
                categories=withheld_categories, config=session.call_policy,
            )
        session.apps = {app_ref: app for app_ref, app in session.apps.items() if app_ref in allowed_refs}
        session.windows.clear()
        session.invalidate_observations()
        return allowed

    async def _list_windows(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
    ) -> dict[str, Any]:
        # One measurement pass for this call (apps and windows).
        cache = self._host_platform.new_measurement_cache()
        if not session.apps:
            await self._refresh_apps(session, cache=cache, audit_action="list_windows")
        app = self._resolve_app(session, request.app_ref) if request.app_ref else None
        assert_windows_computer_use_action_allowed(
            request,
            self._policy,
            config=session.call_policy,
            session=session_ref(session, self._host),
            app=app_descriptor(session, self._host, app) if app else None,
            limits=self._limits,
        )
        if app is not None and app.pid <= 0:
            return result_envelope(
                action="list_windows",
                status="listed",
                ok=True,
                summary="The selected catalog application is not currently running.",
                session=session,
                windows=[],
            )
        windows = await self._refresh_windows(session, app=app, cache=cache, audit_action="list_windows")
        if len(windows) == 1:
            session.active_window_ref = str(windows[0]["window_ref"])
        return result_envelope(
            action="list_windows",
            status="listed",
            ok=True,
            summary=f"Listed {len(windows)} allowed Windows surfaces.",
            session=session,
            windows=windows,
        )

    async def _include_untitled_windows(
        self, result, *, pid=None, window_id=None, previous=None, cache=None,
    ) -> NormalizedRuntimeResult:
        """Fill a discovery omission, never repair a conflicting driver record.

        Only normal, successful lists reach this function. The same measured
        root must survive both discovery and every exact preflight. New rows go
        through normal binding, process checks, policy and grants, not directly
        into session.windows. No fabricated window-instance token.
        """
        rows = result.structured_content.get('windows')
        if not isinstance(rows, list) or len(rows) >= 2000:
            return result
        if window_id is not None and (not pid or rows):
            return result
        if previous is not None and (previous.window_instance_id is not None or previous.title):
            return result
        excluded = {row['window_id'] for row in rows if isinstance(row, dict)
                    and type(row.get('window_id')) is int}
        candidates = await asyncio.to_thread(
            self._host_platform.untitled_windows, pid=pid, window_id=window_id, excluded=excluded, cache=cache,
        )
        extra = []
        for b in candidates:
            if (b.window_id in excluded or (pid is not None and b.pid != pid)
                    or (window_id is not None and b.window_id != window_id)
                    or not b.process_instance_id or b.title or b.minimized or not b.is_on_screen):
                continue
            if previous is not None and (previous.process_instance_id != b.process_instance_id
                    or _identity_changed(b, previous)):
                continue
            extra.append({'pid': b.pid, 'window_id': b.window_id, 'app_name': b.app_name,
                          'title': '', 'bounds': dict(b.bounds), 'is_on_screen': True, 'minimized': False})
        if not extra:
            return result
        return replace(result, structured_content={**result.structured_content, 'windows': rows + extra})

    async def _refresh_windows(
        self,
        session: ComputerUseSession,
        *,
        app: AppBinding | None,
        on_screen_only: bool = False,
        cache: Any = None,
        audit_action: str | None = None,
        window_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Discover, measure and filter windows (``cache``/``audit_action`` as
        for ``_refresh_apps``)."""
        arguments: dict[str, Any] = {"on_screen_only": bool(on_screen_only)}
        if app is not None:
            arguments["pid"] = app.pid
            if app.frame_window_id is not None:
                arguments["window_id"] = app.frame_window_id
        if window_id is not None:
            if app is None:
                raise ComputerUseRuntimeError("Exact related-window discovery requires its measured app")
            arguments["window_id"] = window_id
        result = await session.adapter.call_tool("list_windows", arguments)
        await self._require_backend_success(session, result, "window discovery")
        # Never expand implicit default targeting or launcher attribution. Only
        # explicit catalogs and a natively established related HWND need this.
        if audit_action == 'list_windows' or window_id is not None:
            result = await self._include_untitled_windows(
                result, pid=arguments.get('pid'), window_id=arguments.get('window_id'), cache=cache,
            )
        exact_diagnostic = ({"expected_pid": app.pid, "expected_window_id": window_id}
                            if window_id is not None and app is not None else None)
        if exact_diagnostic is None:
            bindings, projected = bind_windows(session, result)
        else:
            bindings, projected = bind_windows(session, result, diagnostics=exact_diagnostic)
        allowed_bindings: dict[str, WindowBinding] = {}
        allowed_public: list[dict[str, Any]] = []
        public_by_ref = {str(item.get("window_ref")): item for item in projected if isinstance(item, dict)}
        scope = session_ref(session, self._host)
        owns_overlay = getattr(session.indicator, "owns_window", None)
        # Exclude only the current native owner's exact created windows.
        # Titles, same PID, STATIC class and driver names are not identity.
        candidates = [
            binding for binding in bindings
            if not (callable(owns_overlay) and owns_overlay(binding.pid, binding.window_id) is True)
        ]
        # Windows of processes the app catalog did not list got fresh app
        # bindings; measure those too so their app_ref is judged the same way.
        await self._measure_apps(session, only_unmeasured=True, cache=cache)
        host = self._host_platform
        measured = await asyncio.to_thread(
            lambda: [_measured_window(binding, host.classify_window(binding, cache=cache)) for binding in candidates]
        )
        withheld: Counter[str] = Counter()
        exact_withheld: Counter[str] = Counter()
        withheld_categories: set[str] = set()
        measured = await self._scope_hosted_apps(session, measured, cache=cache)
        for binding in measured:
            if app is not None and app.frame_window_id is not None and (
                    binding.window_id != app.frame_window_id or binding.app_ref != app.app_ref):
                continue
            if binding.window_ref in public_by_ref:
                public_by_ref[binding.window_ref] = {**public_by_ref[binding.window_ref], "app_ref": binding.app_ref}
            try:
                assert_windows_computer_use_surface_allowed(
                    window_surface(session, self._host, binding),
                    self._policy,
                    session=scope,
                    expected_ref=binding.window_ref,
                    config=session.call_policy,
                    required_tier="read",
                )
            except ComputerUsePolicyError as refused:
                withheld[decision_audit.decision_source(refused.error)] += 1
                if exact_diagnostic is not None and binding.pid == app.pid and binding.window_id == window_id:
                    exact_withheld[decision_audit.decision_source(refused.error)] += 1
                withheld_categories.update(binding.identity.categories if binding.identity else ())
                continue
            allowed_bindings[binding.window_ref] = binding
            public = public_by_ref.get(binding.window_ref)
            if public is not None:
                allowed_public.append(public)
        if audit_action is not None:
            decision_audit.record_withheld(
                action=audit_action, offered=len(allowed_public), withheld=withheld,
                categories=withheld_categories, config=session.call_policy,
            )
        if exact_diagnostic is not None:
            target_bindings = [b for b in bindings if b.pid == app.pid and b.window_id == window_id]
            allowed_targets = [b for b in allowed_bindings.values() if b.pid == app.pid and b.window_id == window_id]
            if len(allowed_targets) != 1:
                exact_diagnostic.update(
                    bound_target_rows=len(target_bindings), allowed_target_rows=len(allowed_targets),
                    overlay_excluded_rows=sum(
                        b.pid == app.pid and b.window_id == window_id
                        for b in bindings if b not in candidates),
                    policy_withheld=dict(exact_withheld),
                )
                # Same response that failed admission, not a second query.
                # Diagnostics are bounded shapes/counters; no titles or raw rows.
                logger.warning("Computer Use exact discovery loss %s",
                               json.dumps(exact_diagnostic, sort_keys=True, separators=(",", ":")))
        session.windows = allowed_bindings
        session.invalidate_observations()
        return allowed_public

    async def _assert_portable_proposal_current(self, session, app) -> None:
        if app.reviewed_executable_digest is None:
            return
        if app.proposal_ai_instance_id != session.call_ai_instance_id:
            raise self._stale_proposal(app.app_ref, field="app_ref")
        try:
            path = (app.launch_identity or {})["launch_path"]
            current = await asyncio.to_thread(_executable_digest, path)
        except (OSError, KeyError):
            raise self._stale_proposal(app.app_ref, field="image_path") from None
        if current != app.reviewed_executable_digest:
            raise self._stale_proposal(app.app_ref, field="image_path")

    async def _portable_approval_proposal(self, session, app):
        """Keep launch refused; offer only a current policy-eligible file.

        Reuse the public app/subset contract and ordinary request_access ASK.
        Nothing here grants access, dispatches a launch or adds a catalog item.
        Catalog refresh/end revoke this session-local binding normally.
        """
        path = app.launch_identity["launch_path"]
        before = await asyncio.to_thread(_executable_digest, path)
        identity = await asyncio.to_thread(self._host_platform.classify_executable, path)
        if await asyncio.to_thread(_executable_digest, path) != before:
            raise self._stale_proposal(app.app_ref, field="image_path")
        app = replace(app, identity=identity)
        assert_windows_computer_use_app_allowed(
            app_descriptor(session, self._host, app), self._policy,
            session=session_ref(session, self._host), expected_ref=app.app_ref,
            config=session.call_policy, required_tier="read", require_grant=False,
        )
        if not identity.grant_keys:
            return None
        ref = session.issue_app_ref(
            name=app.name, pid=0, launch_identity=app.launch_identity,
            reviewed_executable_digest=before,
            proposal_ai_instance_id=session.call_ai_instance_id,
        )
        app = replace(app, app_ref=ref, discovery_generation=session.app_discovery_generation,
                      reviewed_executable_digest=before,
                      proposal_ai_instance_id=session.call_ai_instance_id)
        session.apps[ref] = app
        return _public_app(app, session)

    async def _launch(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        app = self._resolve_app(session, request.app_ref) if request.app_ref else None
        if app is not None:
            await self._assert_portable_proposal_current(session, app)
            # Judged on its identity now (the file may have changed since it
            # was listed or granted), never on the listing's measurement.
            fresh = await asyncio.to_thread(
                self._host_platform.classify_app, app, thorough=True, cache=None,
            )
            app = replace(app, identity=fresh)
            await self._assert_portable_proposal_current(session, app)
            session.apps[app.app_ref] = app
        executable_path = (
            _review_executable_path(request.executable_path)
            if request.executable_path is not None
            else None
        )
        assert_windows_computer_use_action_allowed(
            request,
            self._policy,
            config=session.call_policy,
            session=session_ref(session, self._host),
            app=app_descriptor(session, self._host, app) if app else None,
            limits=self._limits,
        )
        if executable_path is not None:
            executable_name = ntpath.basename(executable_path)
            host = self._host_platform
            reviewed_app = AppBinding(
                app_ref=session.issue_app_ref(
                    name=executable_name,
                    pid=0,
                    launch_identity={"launch_path": executable_path},
                ),
                name=executable_name,
                process_name=executable_name,
                pid=0,
                running=False,
                active=False,
                launch_identity={"launch_path": executable_path},
                # The file is measured (PE names, provenance), not its name.
                identity=await asyncio.to_thread(host.classify_executable, executable_path),
            )
            try:
                assert_windows_computer_use_app_allowed(
                    app_descriptor(session, self._host, reviewed_app),
                    self._policy,
                    session=session_ref(session, self._host),
                    expected_ref=reviewed_app.app_ref,
                    config=session.call_policy,
                    required_tier="read",
                )
            except ComputerUsePolicyError as refused:
                if refused.error.details.get("cause") != "app_not_granted":
                    raise
                # A missing grant must not hide mandatory/category refusals or
                # manufacture a proposal for an ineligible executable.
                assert_windows_computer_use_app_allowed(
                    app_descriptor(session, self._host, reviewed_app), self._policy,
                    session=session_ref(session, self._host), expected_ref=reviewed_app.app_ref,
                    config=session.call_policy, required_tier="read", require_grant=False,
                )
                proposal = await self._portable_approval_proposal(session, reviewed_app)
                if proposal is None:
                    raise
                self._audit_refusal("launch", refused.error, session, request, session.call_policy)
                return error_envelope(
                    action="launch", session=session,
                    error=replace(refused.error, hint=(
                        "No launch was dispatched. Call request_access using only app_ref, display_name, "
                        "category, tier, has_launch_args and image_path (when present) from apps[0] "
                        "in this response. Do not copy the whole entry. After approval, launch with "
                        "that app_ref only when opening a new instance is intended. "
                        "A catalog refresh invalidates this proposal; it does not install the app."
                    )),
                    apps=[proposal],
                )
        if app is not None and not app.launch_identity:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
                "The selected application has no reviewed launch identity.",
            )
        # A catalog command line with arguments (or a script, a shortcut) runs
        # a command: judged like typing into a terminal (terminal tier full).
        assert_launch_command_allowed(
            session.call_policy,
            command_bearing=bool(app is not None and app.identity is not None and app.identity.launch_arguments),
        )
        launch_identity = (
            {"launch_path": executable_path}
            if executable_path is not None
            else dict(app.launch_identity or {})
        )
        expected_process_name = ntpath.basename(executable_path or "").casefold()
        # One measurement pass for the snapshot and every polling attempt: a
        # process instance (pid + creation time) and an executable file are
        # measured once, a new instance or a changed file again.
        cache = self._host_platform.new_measurement_cache()
        # A single-instance application can open a new HWND in an existing
        # process. Snapshot window identities immediately before the launch.
        await self._refresh_apps(session, cache=cache)
        await self._refresh_windows(session, app=None, on_screen_only=False, cache=cache)
        preexisting_windows = {
            (window.process_instance_id, window.window_id, window.window_instance_id)
            for window in session.windows.values()
        }
        preexisting_instances = {
            candidate.process_instance_id
            for candidate in session.apps.values()
            if candidate.process_instance_id
        }
        arguments = dict(launch_identity)
        arguments["start_minimized"] = bool(request.start_minimized)
        result = await session.adapter.call_tool("launch_app", arguments)
        if result.is_error:
            if result.structured_content.get("code") == "outcome_unknown":
                # The adapter closes its exact backend on RPC timeout. Do not
                # advertise the dead session as active or suggest launch replay.
                return await self._runtime_timeout("launch", session, runtime_result=result)
            # The adapter restores the cause the MCP transport collapsed into
            # one opaque string. Report it instead of a blanket label so a dead
            # driver process is never mistaken for an app-level rejection.
            backend_cause = str(
                result.structured_content.get("code") or "launch_backend_error"
            )[:120]
            backend_dispatch = result.structured_content.get("dispatch_state")
            if backend_dispatch not in {"not_dispatched", "unknown"}:
                backend_dispatch = "unknown"
            if backend_cause == "driver_process_lost":
                hint = (
                    "The Computer Use driver process exited during the launch, so this session can no longer "
                    "serve requests. End the session and start a new one. The launch may still have started the "
                    "application, so reconcile with list_apps before launching again."
                )
            elif backend_dispatch == "not_dispatched":
                hint = (
                    "The driver refused the launch before dispatching it. Refresh app/window discovery to check "
                    "whether the application is already running, then retry only if it is not."
                )
            else:
                hint = (
                    "Refresh app/window discovery to reconcile the result. Do not launch again automatically."
                )
            return error_envelope(
                action="launch",
                status="error",
                error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.LAUNCH_FAILED,
                    message="The backend did not confirm the application launch; the application may already be running.",
                    hint=hint,
                    retryable=False,
                    details={
                        "cause": backend_cause,
                        "dispatch_state": backend_dispatch,
                        **(
                            {"driver_detail": result.structured_content["driver_detail"]}
                            if isinstance(result.structured_content.get("driver_detail"), str)
                            else {}
                        ),
                    },
                ),
                session=session,
                driver=driver_summary(result),
                dispatch_state=backend_dispatch,
            )
        launched_apps: list[dict[str, Any]] = []
        windows: list[dict[str, Any]] = []
        launched_refs: set[str] = set()
        reviewed_image = executable_path or (
            app.identity.image_path if app is not None and app.identity is not None else None
        )
        broker_dispatched = (
            result.structured_content.get("launch_broker") == "desktop_explorer"
            and result.structured_content.get("launch_dispatched") is True
            and result.structured_content.get("pid") is None
        )
        try:
            for _attempt in range(1 if broker_dispatched else _LAUNCH_DISCOVERY_ATTEMPTS):
                await asyncio.sleep(_LAUNCH_DISCOVERY_DELAY_SECONDS)
                await self._refresh_apps(session, cache=cache)
                allowed_app_refs = set(session.apps)
                discovered_windows = await self._refresh_windows(
                    session, app=None, on_screen_only=False, cache=cache,
                )
                # A launcher can create a different executable. The backend PID
                # is only a hint for a newly host-measured access proposal, never
                # evidence of launch association or authority over that child.
                hinted_pid = result.structured_content.get("pid")
                hinted_app = next((candidate for candidate in session.apps.values()
                                   if type(hinted_pid) is int and hinted_pid > 0
                                   and candidate.app_ref in allowed_app_refs
                                   and candidate.pid == hinted_pid and candidate.process_instance_id
                                   and not any(a.pid == hinted_pid and a.frame_window_id is not None for a in session.apps.values())
                                   and candidate.process_instance_id not in preexisting_instances), None)
                if hinted_app is not None:
                    proposal = _public_app(hinted_app, session)
                    if session.access_mode == "grant" and proposal.get("granted") is False:
                        return error_envelope(
                            action="launch", status="blocked", session=session,
                            error=ComputerUseErrorContract(
                                code=ComputerUseErrorCode.POLICY_DENIED,
                                message="The launch runtime reported a different running application that needs its own access grant.",
                                hint="Request access with the returned app entry, then list_windows. Do not launch the application again.",
                                retryable=False, details={"cause": "launch_child_access_required"},
                            ),
                            apps=[proposal], windows=[], driver=driver_summary(result),
                            verification={"process_discovered": True, "launch_association_verified": False,
                                          "window_discovered": False},
                        )
                exact_candidates = [
                    candidate
                    for candidate in session.apps.values()
                    if candidate.pid > 0
                    and candidate.process_instance_id
                    and (
                        candidate.process_instance_id not in preexisting_instances
                        or any(
                            window.app_ref == candidate.app_ref
                            and (window.process_instance_id, window.window_id, window.window_instance_id)
                            not in preexisting_windows
                            for window in session.windows.values()
                        )
                    )
                    and (
                        candidate.launch_identity == launch_identity
                        # Native running-process rows need not repeat their
                        # catalog launch token. Only the host-measured AUMID
                        # can associate a new package process/window; never
                        # its display name or the backend's PID hint alone.
                        or (isinstance(launch_identity.get("aumid"), str)
                            and candidate.identity is not None
                            and candidate.identity.app_id is not None
                            and candidate.identity.app_id.casefold()
                            == launch_identity["aumid"].casefold())
                        or (reviewed_image is not None and candidate.identity is not None
                            and candidate.identity.image_path is not None
                            and _same_executable_path(candidate.identity.image_path, reviewed_image))
                        or (
                            executable_path is not None
                            and _same_executable_path(
                                str((candidate.launch_identity or {}).get("launch_path") or ""),
                                executable_path,
                            )
                        )
                        or (
                            expected_process_name
                            and ntpath.basename(candidate.process_name).casefold()
                            == expected_process_name
                        )
                    )
                ]
                # A native process row and its exact package-window binding
                # are two views of the SAME measured process, not two launches.
                # Prefer window scope only for that identical instance/AUMID;
                # distinct frames/processes remain ambiguous.
                scoped_identities = {(c.pid, c.process_instance_id, c.identity.app_id.casefold())
                    for c in exact_candidates if c.frame_window_id is not None
                    and c.identity is not None and c.identity.app_id}
                exact_candidates = [c for c in exact_candidates if c.frame_window_id is not None
                    or c.identity is None or not c.identity.app_id
                    or (c.pid, c.process_instance_id, c.identity.app_id.casefold()) not in scoped_identities]
                # Several windows of ONE process instance are one launch, not
                # several. Measured live: launching Notepad while its single
                # process already owned five windows reported
                # launch_target_ambiguous, so an ordinary multi-window app could
                # not be launched at all. Prefer the window-bound row of each
                # measured instance; only distinct instances stay ambiguous.
                by_process_instance: dict[tuple[int, str], Any] = {}
                for candidate in exact_candidates:
                    instance_key = (candidate.pid, str(candidate.process_instance_id))
                    held = by_process_instance.get(instance_key)
                    if held is None or (held.frame_window_id is None
                                        and candidate.frame_window_id is not None):
                        by_process_instance[instance_key] = candidate
                exact_candidates = list(by_process_instance.values())
                if len(exact_candidates) > 1:
                    return error_envelope(
                        action="launch",
                        status="error",
                        error=ComputerUseErrorContract(
                            code=ComputerUseErrorCode.AMBIGUOUS_WINDOW,
                            message="More than one newly launched process matched the requested application.",
                            hint="Use list_windows to select one current window before continuing.",
                            retryable=False,
                            details={"cause": "launch_target_ambiguous"},
                        ),
                        session=session,
                    )
                launched_refs = {
                    candidate.app_ref for candidate in exact_candidates
                }
                launched_apps = [_public_app(candidate, session) for candidate in exact_candidates]
                if launched_refs:
                    windows = [
                        public
                        for public in discovered_windows
                        if (
                            (binding := session.windows.get(str(public.get("window_ref") or "")))
                            is not None
                            and binding.app_ref in launched_refs
                            and (
                                binding.process_instance_id not in preexisting_instances
                                or (binding.process_instance_id, binding.window_id, binding.window_instance_id)
                                not in preexisting_windows
                            )
                        )
                    ]
                    if windows:
                        break
        except Exception:
            if not session.active or session.cancelled:
                raise
            return error_envelope(
                action="launch",
                status="error",
                error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.WINDOW_NOT_FOUND,
                    message="The application launch returned, but target discovery could not be completed.",
                    hint="Refresh list_apps and list_windows; the Computer Use session remains active.",
                    retryable=False,
                    details={"cause": "launch_verification_failed"},
                ),
                session=session,
            )

        if not launched_refs:
            if broker_dispatched:
                return result_envelope(
                    action="launch", status="dispatched", ok=True, session=session,
                    summary="Desktop Explorer accepted the launch request; the application and window are not verified. Use list_apps(query=the requested app name), request_access for the exact running app if needed, then list_windows. Do not launch again automatically.",
                    dispatch_state="complete", effect_state="unverified",
                    driver=driver_summary(result),
                    verification={"launch_dispatched": True, "process_discovered": False,
                                  "window_discovered": False, "launch_association_verified": False},
                )
            return error_envelope(
                action="launch",
                status="error",
                error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.WINDOW_NOT_FOUND,
                    message="No new process could be uniquely associated with the launch request.",
                    hint="Use list_apps(query=the requested app name), request_access for the exact running app if needed, then list_windows. Do not launch again automatically.",
                    retryable=False,
                    details={"cause": "launch_target_not_discovered"},
                ),
                session=session,
                # Explorer's ACK predicate is not a generic non-dispatch
                # verdict. Other launch routes may have activated an app but
                # supplied no independently attributable target. Omit unknown
                # dispatch rather than publishing a replay-safe-looking false.
                verification={"launch_association_verified": False},
            )
        verification = {
            "process_discovered": True,
            "window_discovered": bool(windows),
            "timed_out": not windows,
        }
        if not windows:
            return error_envelope(
                action="launch",
                status="launch_timeout",
                error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.LAUNCH_TIMEOUT,
                    message="The launched process was verified, but no observable window appeared before timeout.",
                    hint="Use list_windows with the returned app_ref before deciding whether another launch is safe.",
                    retryable=False,
                ),
                session=session,
                apps=launched_apps,
                windows=[],
                driver=driver_summary(result),
                verification=verification,
            )
        if len(windows) == 1:
            session.active_window_ref = str(windows[0]["window_ref"])
        return result_envelope(
            action="launch",
            status="launched",
            ok=True,
            summary=f"Launched {(app.name if app else ntpath.basename(executable_path or 'application'))[:200]}.",
            session=session,
            apps=launched_apps,
            windows=windows,
            driver=driver_summary(result),
            verification=verification,
        )

    async def _observe(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        window = await self._resolve_action_window(session, request.window_ref)
        session.active_window_ref = window.window_ref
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
        if window.minimized:
            session.invalidate_observations()
            return result_envelope(
                action="observe", status="error", ok=False, session=session,
                target=public_target(window), dispatch_state="not_dispatched",
                observation_state="unavailable",
                summary="The target window is minimized; restore it before observation.",
                error=ComputerUseErrorContract(
                    code=ComputerUseErrorCode.BACKEND_ERROR,
                    message="A minimized window cannot provide a reliable observation.",
                    retryable=False,
                    hint="Use activate_window with this window_ref to restore the exact authorized window, then use its fresh observation. No observation input was dispatched.",
                    details={"cause": "window_minimized"},
                ).to_dict(),
            )
        observation, public, segments, driver = await self._observe_internal(
            session,
            window,
            query=request.query,
            preflight=False,
        )
        return result_envelope(
            action="observe",
            status="observed",
            ok=True,
            summary="Captured a fresh window-scoped observation.",
            session=session,
            target=public_target(window),
            observation=public,
            output_segments=segments,
            driver=driver_summary(driver),
            verification={"fresh": True, "observation_id": observation.observation_id},
        )

    async def _capture_exact_pixels(self, window: WindowBinding, status: str) -> NormalizedRuntimeResult:
        return await asyncio.wait_for(
            asyncio.to_thread(self._host_platform.capture_window, window, accessibility_status=status),
            timeout=8.0,
        )

    async def _observe_internal(
        self,
        session: ComputerUseSession,
        window: WindowBinding,
        *,
        query: str | None = None,
        preflight: bool = True,
    ) -> tuple[
        ObservationBinding,
        dict[str, Any],
        list[dict[str, Any]],
        NormalizedRuntimeResult,
    ]:
        if preflight:
            window = await self._preflight_window(
                session,
                window,
                require_unchanged=False,
            )
        arguments: dict[str, Any] = {
            "session": session.driver_session_id,
            "pid": window.pid,
            "window_id": window.window_id,
            "include_screenshot": True,
        }
        if query is not None:
            arguments["query"] = query
        if window.native_capture_only:
            # Exact preflight just proved this root outside the driver's list.
            # get_window_state repeats that same lookup, so select PrintWindow
            # up front. Never turn a failed driver call into a target grant.
            result = await self._capture_exact_pixels(window, 'unavailable')
        else:
            # list_windows bounds are NOT the screenshot's coordinate origin.
            before_frame = await asyncio.to_thread(self._host_platform.measure_window_frame, window)
            result = await session.adapter.call_tool("get_window_state", arguments)
            if any(key in result.structured_content and result.structured_content[key] != expected
                   for key, expected in (("pid", window.pid), ("window_id", window.window_id))):
                raise ComputerUseRuntimeError("Observation result target identity does not match the authorized window")
            fallback_status = _uia_failure_status(result)
            if fallback_status is None:
                await self._require_backend_success(session, result, "observation")
                after_frame = await asyncio.to_thread(self._host_platform.measure_window_frame, window)
                if before_frame != after_frame:
                    session.invalidate_observations()
                    raise ObservationGeometryUnsettled("Window moved during screenshot observation", "observation_frame_changed")
                try:
                    after_frame = resolve_cua_capture_frame(after_frame, result)
                except CaptureFrameAmbiguous:
                    # Reject ambiguous pixels AND their element coordinates.
                    fallback_status = 'unavailable'
                else:
                    result = replace(result, structured_content={**result.structured_content, "coordinate_frame": after_frame})
            if fallback_status is not None:
                window = await self._preflight_window(session, window, require_unchanged=True)
                result = await self._capture_exact_pixels(window, fallback_status)
            # Native-only capture never uses the named Cua session.
            session.touch_driver_session()
        # A successful screenshot without an accessibility payload is still a
        # pixel observation. Malformed non-null arrays/counts remain errors.
        if result.structured_content.get("elements") is None and result.structured_content.get("element_count") in (None, 0):
            result = replace(result, structured_content={**result.structured_content,
                "elements": [], "element_count": 0, "accessibility_status": "unavailable"})
        # Validate everything before storing pixels or replacing current authority.
        # validate_only: the real bind below mints the refs and rewrites the tree,
        # so this trial must not pay one HMAC per element for results it discards.
        trial = replace(session, observations=dict(session.observations),
                        latest_observation_by_window=dict(session.latest_observation_by_window),
                        seen_driver_snapshot_ids=set(session.seen_driver_snapshot_ids))
        bind_observation(trial, window, result, ttl_seconds=self._limits.max_snapshot_age_ms / 1000,
                         validate_only=True)
        _mime, data, _digest = _validated_screenshot(
            result, result.structured_content["screenshot_width"], result.structured_content["screenshot_height"],
        )
        asset = await store_observation_image(session, data, title="Computer Use window observation")
        window = await self._preflight_window(session, window, require_unchanged=True)
        observation, public, segments = bind_observation(
            session, window, result,
            ttl_seconds=self._limits.max_snapshot_age_ms / 1000,
            screenshot_asset=asset,
        )
        return observation, public, segments, result

    async def _zoom(
        self, request: ComputerUseActionRequest, *, session: ComputerUseSession,
    ) -> dict[str, object]:
        """Read a bounded crop of the existing frame; never replace input authority."""
        import base64
        import hashlib
        import io
        from pathlib import Path
        from PIL import Image

        window = self._resolve_window(session, request.window_ref)
        observation_id = request.observation_id or session.latest_observation_by_window.get(window.window_ref)
        observation = session.observations.get(str(observation_id or ""))
        if (observation is None or observation.window_ref != window.window_ref
                or session.latest_observation_by_window.get(window.window_ref) != observation.observation_id
                or observation.age_seconds() * 1000 > self._limits.max_snapshot_age_ms):
            raise ComputerUsePolicyError(ComputerUseErrorCode.STALE_OBSERVATION, "Zoom requires a current window observation.")
        self._assert_local_window_target(session, window)
        assert_windows_computer_use_action_allowed(
            request, self._policy, config=session.call_policy,
            session=session_ref(session, self._host),
            window=window_ref(session, self._host, window),
            surface=window_surface(session, self._host, window), limits=self._limits,
            observation=observation_contract(session, self._host, window, observation),
        )
        region = request.region
        if (not isinstance(region, (tuple, list)) or len(region) != 4
                or any(isinstance(v, bool) or not isinstance(v, int) for v in region)):
            raise ComputerUseContractError(ComputerUseErrorCode.INVALID_INPUT, "Zoom region must be [x0,y0,x1,y1] integer screenshot pixels.", field_name="region")
        x0, y0, x1, y1 = region
        if not (0 <= x0 < x1 <= observation.screenshot_width and 0 <= y0 < y1 <= observation.screenshot_height):
            raise ComputerUseContractError(ComputerUseErrorCode.INVALID_INPUT, "Zoom region is outside the source screenshot.", field_name="region")
        if not observation.capture_path or not observation.asset_ref:
            raise ComputerUseRuntimeError("Zoom source has no managed capture file")
        path = Path(observation.capture_path)
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            raise ComputerUseRuntimeError("Zoom source capture is unavailable")
        pixels = await asyncio.to_thread(path.read_bytes)
        if hashlib.sha256(pixels).hexdigest() != observation.screenshot_digest:
            raise ComputerUseRuntimeError("Zoom source capture no longer matches the observation")
        with Image.open(io.BytesIO(pixels)) as image:
            if image.size != (observation.screenshot_width, observation.screenshot_height):
                raise ComputerUseRuntimeError("Zoom source dimensions changed")
            crop = image.crop(tuple(region))
            output = io.BytesIO(); crop.save(output, format="PNG")
        crop_data = base64.b64encode(output.getvalue()).decode("ascii")
        asset = await store_observation_image(session, crop_data, title="Computer Use observation crop")
        screenshot = {**asset, "width": x1 - x0, "height": y1 - y0,
                      "source_region": list(region), "source_observation_id": observation.observation_id,
                      "source_coordinate_frame": dict(observation.coordinate_frame)}
        return result_envelope(
            action="zoom", status="observed", ok=True, summary="Cropped the existing observation; coordinate authority is unchanged.",
            session=session, target=public_target(window),
            observation={"observation_id": observation.observation_id, "window_ref": window.window_ref, "screenshot": screenshot},
            output_segments=[{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{crop_data}", "detail": "auto"},
                              "asset_ref": asset["asset_ref"], "capture_path": asset["capture_path"],
                              "source_region": list(region), "source_observation_id": observation.observation_id}],
            verification={"fresh": False, "original_coordinate_authority_unchanged": True},
        )

    def _assert_local_window_target(
        self,
        session: ComputerUseSession,
        window: WindowBinding,
    ) -> WindowBinding:
        self._host_platform.assert_live_process_instance(
            window.pid,
            window.process_instance_id,
        )
        try:
            self._host_platform.assert_default_input_desktop()
        except WindowsDesktopGuardError as exc:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.PROTECTED_SURFACE,
                "The default interactive Windows desktop is not active.",
            ) from exc
        assert_windows_computer_use_surface_allowed(
            window_surface(session, self._host, window),
            self._policy,
            session=session_ref(session, self._host),
            expected_ref=window.window_ref,
            config=session.call_policy,
            required_tier="read",
        )
        return window

    async def _preflight_window(
        self,
        session: ComputerUseSession,
        window: WindowBinding,
        *,
        require_unchanged: bool,
    ) -> WindowBinding:
        self._assert_local_window_target(session, window)
        result = await session.adapter.call_tool(
            "list_windows",
            {"pid": window.pid, "window_id": window.window_id, "on_screen_only": False},
        )
        await self._require_backend_success(session, result, "target preflight")
        native_only = result.structured_content.get('windows') == []
        result = await self._include_untitled_windows(
            result, pid=window.pid, window_id=window.window_id, previous=window,
        )
        current = self._window_from_preflight(session, window, result.structured_content)
        current = replace(current, native_capture_only=native_only)
        # Every preflight measures the window again (class, process, category,
        # privilege); nothing security-relevant is carried over or taken from
        # the driver.
        identity = await asyncio.to_thread(self._host_platform.classify_window, current)
        current = _measured_window(current, identity)
        changed = (
            current.target_identity() != window.target_identity()
            or current.native_capture_only != window.native_capture_only
            or current.title != window.title
            or current.app_name != window.app_name
            or current.is_on_screen != window.is_on_screen
            or _identity_changed(current, window)
        )
        if require_unchanged and changed:
            session.invalidate_observations()
            # Only bounds may be classified as settlement. Identity, visibility,
            # title/class and security changes retain their strict denial path.
            if current.bounds != window.bounds and replace(current, bounds=window.bounds) == window:
                self._assert_local_window_target(session, current)
                raise ObservationBoundsChanged()
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.STALE_OBSERVATION,
                "The target window changed after the observation.",
            )
        session.windows[window.window_ref] = current
        assert_windows_computer_use_surface_allowed(
            window_surface(session, self._host, current),
            self._policy,
            session=session_ref(session, self._host),
            expected_ref=current.window_ref,
            config=session.call_policy,
            required_tier="read",
        )
        return current

    @staticmethod
    def _window_from_preflight(
        session: ComputerUseSession,
        previous: WindowBinding,
        structured: dict[str, Any],
    ) -> WindowBinding:
        raw_windows = structured.get("windows")
        if not isinstance(raw_windows, list):
            raw_windows = []
        matches = [item for item in raw_windows if isinstance(item, dict)
                   and item.get('window_id') == previous.window_id]
        if (len(matches) != 1 or type(matches[0].get('pid')) is not int
                or type(matches[0]['window_id']) is not int or matches[0]['pid'] != previous.pid):
            session.invalidate_observations()
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.STALE_OBSERVATION,
                "The exact target PID/HWND could not be uniquely revalidated.",
                hint="Refresh list_windows and inspect the exact window again. Do not replay old coordinates.",
            )
        match = matches[0]
        bounds = match.get("bounds")
        if not isinstance(bounds, dict):
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
                "The target window bounds could not be resolved.",
            )
        try:
            normalized_bounds = {key: int(bounds[key]) for key in ("x", "y", "width", "height")}
        except (KeyError, TypeError, ValueError) as exc:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
                "The target window bounds are invalid.",
            ) from exc
        if normalized_bounds["width"] <= 0 or normalized_bounds["height"] <= 0:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
                "The target window has invalid dimensions.",
            )
        instance = _instance_identity(match, "window_instance_id", "window_creation_time", "creation_time")
        if instance is not None and previous.window_instance_id is not None and instance != previous.window_instance_id:
            session.invalidate_observations()
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.STALE_OBSERVATION,
                "The window instance was replaced; rediscover its window_ref.",
            )
        # Geometry, visibility and title come from the driver; class, category,
        # privilege and secure state are measured by the host (the caller
        # re-measures right after this), never read from this payload.
        return replace(
            previous,
            app_name=str(match.get("app_name") or previous.app_name)[:300],
            title=str(match.get("title") or "")[:500],
            bounds=normalized_bounds,
            minimized=bool(match.get("minimized")),
            is_on_screen=bool(match.get("is_on_screen", True)),
            window_instance_id=instance or previous.window_instance_id,
        )

    @staticmethod
    def _resolve_app(
        session: ComputerUseSession,
        app_ref: str | None,
    ) -> AppBinding:
        app = session.apps.get(str(app_ref or ""))
        if app is None:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.SCOPE_MISMATCH,
                "The app_ref is not current for this session.",
                hint="Call list_apps again and use its latest app_ref; catalog refresh revokes previous refs.",
            )
        return app

    async def _resolve_action_window(
        self,
        session: ComputerUseSession,
        window_ref_value: str | None,
    ) -> WindowBinding:
        if window_ref_value is None and not session.windows:
            await self._refresh_windows(
                session,
                app=None,
                on_screen_only=False,
            )
        return self._resolve_window(session, window_ref_value)

    @staticmethod
    def _resolve_window(
        session: ComputerUseSession,
        window_ref_value: str | None,
    ) -> WindowBinding:
        resolved_ref = window_ref_value or session.active_window_ref
        if resolved_ref is None and len(session.windows) == 1:
            resolved_ref = next(iter(session.windows))
        window = session.windows.get(str(resolved_ref or ""))
        if window is None:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.SCOPE_MISMATCH,
                "The window_ref is not current for this session.",
                hint="Call list_windows with the current app_ref and use its returned window_ref before another catalog refresh.",
            )
        return window


def _uia_failure_status(result: NormalizedRuntimeResult) -> str | None:
    """Narrow opt-in: never convert a transport/target/policy failure to pixels."""
    if not result.is_error:
        return None
    code = str(result.structured_content.get("code") or "").casefold()
    message = str(result.error_message or "").casefold()
    text = f"{code} {message}"
    if any(marker in text for marker in (
        "outcome_unknown", "disconnected", "connection", "session not", "session_not",
        "not found", "not_found", "invalid window", "invalid_window", "wrong target",
        "access denied", "access_denied", "secure desktop", "protected", "scope",
    )):
        return None
    if not any(marker in text for marker in ("uia", "ui automation", "accessibility", "ax_tree")):
        return None
    return "timeout" if "timeout" in text or "timed out" in text else "unavailable"


__all__ = ["ComputerUseDiscoveryMixin"]
