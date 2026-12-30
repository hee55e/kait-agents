"""Session-bound safety authority behind KAIT's single Computer Use tool."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import inspect
import logging
import math
import os
import platform
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import fields as dataclass_fields
from dataclasses import replace
from typing import Any, Callable
from uuid import uuid4

from kait_os_main.contracts.computer_use.actions import (
    COMPUTER_USE_RELEASE_ACTIONS,
    COMPUTER_USE_SESSION_END_ACTIONS,
    COMPUTER_USE_STOP_ACTIONS,
)
from kait_os_main.contracts.computer_use.errors import (
    ComputerUseContractError,
    ComputerUseErrorCode,
    ComputerUseErrorContract,
    ComputerUsePolicyError,
)
from kait_os_main.contracts.computer_use.models import (
    ComputerUseAction,
    ComputerUseActionRequest,
    ComputerUseHostBinding,
)
from kait_os_main.services.runtime import (
    computer_use_owner_runtime as owner_runtime,
)
from kait_os_main.services.system.config_provider import (
    ComputerUseConnectorConfig,
    parse_computer_use_config,
)

from . import decision_audit, read_timing
from . import grants as access_grants
from .authority_discovery import ComputerUseDiscoveryMixin
from .authority_input import ComputerUseInputMixin
from .authority_screen import ComputerUseScreenMixin
from .authority_results import (
    BackendFailure,
    backend_error,
    driver_summary,
    error_envelope,
    result_envelope,
)
from .contract_projection import app_descriptor, session_ref
from .host_platform import (
    CONTROLLER_ELEVATED,
    CONTROLLER_ORDINARY,
    HostPlatform,
    select_host_platform,
)
from .policy import (
    DEFAULT_COMPUTER_USE_INPUT_LIMITS,
    DEFAULT_WINDOWS_COMPUTER_USE_POLICY,
    ComputerUseInputLimits,
    WindowsComputerUsePolicy,
    assert_windows_computer_use_action_allowed,
    assert_windows_computer_use_app_allowed,
    validate_request,
)
from .runtime_adapters import CuaDriverMCPAdapter, NormalizedRuntimeResult
from .session_state import ComputerUseSession, ProcessIdentityError

logger = logging.getLogger(__name__)

AdapterFactory = Callable[..., Any]
IndicatorFactory = Callable[..., Any]

# Per-call connector policy snapshot. The handler loads COMPUTER_USE_CONFIG with
# the shared Tool Gate's loader (which reads this same context key first) and
# attaches ``dataclasses.asdict(config)`` here; owner RPC forwards the context
# unchanged. The authority never reads the policy store itself.
COMPUTER_USE_POLICY_CONTEXT_KEY = "computer_use_config"
_POLICY_SNAPSHOT_FIELDS = frozenset(
    item.name for item in dataclass_fields(ComputerUseConnectorConfig)
)

ComputerUseOwnerRegistry = owner_runtime.ComputerUseOwnerRegistry
SessionOwnershipRecord = owner_runtime.SessionOwnershipRecord
get_computer_use_owner_registry = owner_runtime.get_computer_use_owner_registry


def _driver_process_pid(adapter: Any) -> int | None:
    """The Cua driver's MCP root process id, from the adapter's process lease."""
    metadata = getattr(adapter, "ownership_metadata", None)
    if not callable(metadata):
        return None
    try:
        identity = (metadata() or {}).get("process_identity")
    except Exception:
        return None
    pid = identity.get("pid") if isinstance(identity, Mapping) else None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None


def _context_ai_instance(context: Mapping[str, object] | None) -> str | None:
    value = context.get("ai_instance_id") if isinstance(context, Mapping) else None
    return value[:128] if isinstance(value, str) and value.strip() else None


class DesktopComputerUseAuthority(
    ComputerUseDiscoveryMixin,
    ComputerUseInputMixin,
    ComputerUseScreenMixin,
):
    """Own sessions, cancellation, and the closed Cua facade."""

    def __init__(
        self,
        *,
        adapter_factory: AdapterFactory = CuaDriverMCPAdapter,
        indicator_factory: IndicatorFactory | None = None,
        policy: WindowsComputerUsePolicy | None = None,
        limits: ComputerUseInputLimits | None = None,
        platform_name: str = sys.platform,
        owner_registry: ComputerUseOwnerRegistry | None = None,
        owner_id: str | None = None,
        host_platform: HostPlatform | None = None,
    ) -> None:
        self._adapter_factory = adapter_factory
        # The single host selection point. None means this host has no
        # Computer Use implementation; start refuses with unsupported_platform.
        self._host_platform = (
            host_platform
            if host_platform is not None
            else select_host_platform(platform_name)
        )
        if indicator_factory is None and self._host_platform is not None:
            indicator_factory = self._host_platform.new_indicator
        self._indicator_factory = indicator_factory
        # Protected-surface tables only. What the owner may relax per call
        # (input into password/PIN/code fields, allow_sensitive_field_input)
        # comes from the call's COMPUTER_USE_CONFIG snapshot, never from an
        # authority-side override.
        self._policy = policy or DEFAULT_WINDOWS_COMPUTER_USE_POLICY
        self._limits = limits or replace(
            DEFAULT_COMPUTER_USE_INPUT_LIMITS,
            max_snapshot_age_ms=120_000,
        )

        self._owner_registry = owner_registry or get_computer_use_owner_registry()
        self._owner_id = owner_id or self._owner_registry.new_owner_id()
        self._owner_registered = False
        host_seed = platform.node().encode("utf-8", errors="replace")
        # The binding's platform comes from the selected host implementation.
        # No implementation, no binding: start refuses before any session
        # (which is the only thing that uses the binding) exists.
        self._host: ComputerUseHostBinding | None = (
            ComputerUseHostBinding(
                host_id=f"host_{hashlib.sha256(host_seed).hexdigest()[:24]}",
                boot_id=f"boot_{uuid4().hex}",
                platform=self._host_platform.device_platform,
            )
            if self._host_platform is not None
            else None
        )
        self._sessions: dict[str, ComputerUseSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._driver_keepalive_tasks: dict[str, asyncio.Task[None]] = {}
        # One backend-independent watchdog per session (idle end, orphaned stop).
        self._session_watchdog_tasks: dict[str, asyncio.Task[None]] = {}
        # Starts between their claim and the published active record (token ->
        # user id) and the public ids they created: an owner kill counts them
        # as "starting" and each start refuses itself if a kill ran meanwhile.
        self._starts_in_flight: dict[object, str] = {}
        self._starting_public_ids: set[str] = set()
        # One owner-kill close per session: a later pass (the final sweep)
        # joins a close still running instead of closing the session again.
        self._owner_kill_closes: dict[str, asyncio.Future[bool]] = {}

    async def execute(
        self,
        payload: dict[str, Any],
        *,
        context: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Validate and execute exactly one closed public action."""

        raw_action = str(payload.get("action", ""))[:64] if isinstance(payload, dict) else ""
        if raw_action in {"run", "reset"}:
            # Code orchestrates individually gated native calls. Never take the
            # native user lock around the interpreter or swallow HITL control flow.
            from .code_runtime import execute_authority_code_action
            return await execute_authority_code_action(self, payload, context=dict(context or {}))
        session: ComputerUseSession | None = None
        kait_session_id: str | None = None
        request: ComputerUseActionRequest | None = None
        policy_config: ComputerUseConnectorConfig | None = None
        try:
            if not isinstance(payload, dict):
                raise ComputerUseContractError(
                    ComputerUseErrorCode.INVALID_INPUT,
                    "Computer Use request must be an object",
                )
            action = payload.get("action")
            branch = {key: value for key, value in payload.items() if key != "action"}
            request = validate_request(action, branch, limits=self._limits)
            raw_action = request.action.value
            user_id, kait_session_id = self._context_identity(context)
            try:
                policy_config = self._policy_snapshot(request, context)
            except ComputerUsePolicyError as refused:
                if (refused.error.details or {}).get("cause") != "connector_disabled":
                    raise
                # The owner's policy for this call disables the connector (a
                # Connector Profile projection, say). The tool is hidden from
                # the model, which then cannot send a stop, so this caller's
                # own session ends now instead of waiting for idle end.
                raise await self._end_session_disabled_by_snapshot(refused, context or {}) from None
            if request.action is ComputerUseAction.START:
                # This process's own stop fence before any Redis work: under a
                # hung Redis a fenced start is still refused as fenced.
                remaining = self._owner_registry.local_start_fence_remaining(user_id)
                if remaining > 0:
                    raise self._owner_stop_fence_error(remaining)
            lock = self._locks.setdefault(user_id, asyncio.Lock())
            signalled: ComputerUseSession | None = None
            # cancel's physical stop, done before the lock and any Redis call.
            physical_stop: bool | None = None
            try:
                if request.action in COMPUTER_USE_SESSION_END_ACTIONS:
                    # An in-flight action holds the user lock for up to its
                    # whole bounded duration. Signal the stop first so it ends
                    # now; the cleanup itself still runs inside the lock below.
                    signalled = self._signal_session_end(user_id, kait_session_id, request.action)
                    if signalled is not None and request.action is ComputerUseAction.CANCEL:
                        # The physical-Esc path now, before the user lock and
                        # before any Redis call: input released, backend
                        # revoked, indicator off. Only the record waits.
                        physical_stop = await self._force_close_physical(signalled)
                    # A session another process owns gets the stop right away,
                    # never queued behind this process's own forwarded call
                    # (which holds this user lock for its whole forward).
                    remote = await self._dispatch_session_end_to_remote_owner(
                        payload=dict(payload),
                        request=request,
                        user_id=user_id,
                        kait_session_id=kait_session_id,
                        context=context or {},
                    )
                    if remote is not None:
                        return remote
                with read_timing.read_stage("owner_registration"):
                    await self._ensure_owner_registered()
                with read_timing.read_stage("user_lock"):
                    await lock.acquire()
            except asyncio.CancelledError:
                if signalled is not None:
                    # The stop signalled its session but was cancelled before
                    # it could clean up: finish on the physical-Esc path so a
                    # signalled session never lingers half-stopped.
                    await self._close_after_task_cancel(user_id, kait_session_id)
                raise
            try:
                try:
                    session = self._sessions.get(user_id)
                    is_stop = request.action in COMPUTER_USE_STOP_ACTIONS
                    if is_stop and session is not None and session.kait_session_id == kait_session_id:
                        # This process's own session: the stop's local effect
                        # first, then Redis (ownership, record), bounded.
                        return await self._stop_local_session(
                            request,
                            session,
                            payload=dict(payload),
                            user_id=user_id,
                            kait_session_id=kait_session_id,
                            context=context or {},
                            physical_stop=physical_stop if session is signalled else None,
                        )
                    if is_stop:
                        # A stop never starts a session: with none here it goes
                        # to the durable owner, every Redis step bounded.
                        return await self._dispatch_nonlocal(
                            payload=dict(payload),
                            request=request,
                            user_id=user_id,
                            kait_session_id=kait_session_id,
                            context=context or {},
                        )
                    if (
                        request.action is not ComputerUseAction.START
                        and (
                            session is None
                            or session.kait_session_id != kait_session_id
                        )
                    ):
                        # Bounded like a stop's registry steps: a Redis that
                        # does not answer is reported (retryable), never awaited.
                        try:
                            record = await owner_runtime.await_owner_step(
                                self._owner_registry.lookup(user_id, kait_session_id),
                                timeout=owner_runtime.stop_redis_step_seconds(),
                                label="owner lookup",
                            )
                            if (
                                record is not None
                                and not record.lease_current
                                and record.state != "ended"
                            ):
                                record = await owner_runtime.await_owner_step(
                                    self._owner_registry.recover_expired_owner(record),
                                    timeout=owner_runtime.stop_forward_bound_seconds(),
                                    label="owner recovery",
                                )
                        except TimeoutError:
                            logger.warning(
                                "Computer Use %s: the owner registry did not answer in time",
                                request.action.value,
                            )
                            return self._owner_blocked_result(
                                action=request.action.value,
                                lifecycle_state="unknown",
                                cleanup_pending=False,
                            )
                        if record is None or (
                            record.state == "ended" and record.cleanup_complete is True
                        ):
                            # Nothing starts on its own: start is explicit.
                            raise self._session_inactive_error(
                                policy_config, previously_ended=record is not None)
                        return await self._dispatch_nonlocal(
                            payload=dict(payload),
                            request=request,
                            user_id=user_id,
                            kait_session_id=kait_session_id,
                            context=context or {},
                            policy_config=policy_config,
                        )
                    if session is not None and session.kait_session_id == kait_session_id:
                        with read_timing.read_stage("owner_admission"):
                            admitted = await self._admit_local_session(
                                session,
                                allow_cleanup_pending=(
                                    request.action in COMPUTER_USE_SESSION_END_ACTIONS
                                    or request.action is ComputerUseAction.START
                                ),
                            )
                        if admitted is None:
                            # The owner registry did not answer in time.
                            return self._owner_blocked_result(
                                action=request.action.value,
                                lifecycle_state="unknown",
                                cleanup_pending=False,
                            )
                        if not admitted and request.action is not ComputerUseAction.START:
                            return await self._dispatch_nonlocal(
                                payload=dict(payload),
                                request=request,
                                user_id=user_id,
                                kait_session_id=kait_session_id,
                                context=context or {},
                            )
                    return await self._dispatch(
                        request,
                        user_id=user_id,
                        kait_session_id=kait_session_id,
                        context=context or {},
                        policy_config=policy_config,
                    )
                except asyncio.CancelledError:
                    # The tool task was cancelled (turn stop, tool timeout,
                    # emergency cancel). Inside the lock a local session for
                    # this KAIT session exists only if this call dispatched to
                    # it; end it so session and indicator never outlive the
                    # task. An ordinary call cancelled while still queued for
                    # the lock leaves the session alone; a cancel/end cancelled
                    # there already signalled it and is closed above instead.
                    await self._close_after_task_cancel(user_id, kait_session_id)
                    raise
            finally:
                lock.release()
        except (ComputerUseContractError, ComputerUsePolicyError) as exc:
            self._audit_refusal(raw_action or "unknown", exc.error, session, request, policy_config)
            busy = exc.error.code is ComputerUseErrorCode.COMPUTER_BUSY
            # A result never carries another KAIT session's session (this
            # user's local session may belong to one); busy names none.
            own = session if session is not None and session.kait_session_id == kait_session_id else None
            return error_envelope(
                action=raw_action or "unknown",
                error=exc.error,
                session=None if busy else own,
                status="blocked" if busy else "error",
            )
        except BackendFailure as exc:
            if session is not None and session.cancelled:
                return result_envelope(
                    action=raw_action or "unknown",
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
            logger.warning(
                "Windows Computer Use backend failed for action %s: %s (%s)",
                raw_action, exc.cause, exc.dispatch_state,
            )
            return backend_error(
                action=raw_action or "unknown",
                session=session,
                outcome_unknown=exc.outcome_unknown,
                cause=exc.cause,
                dispatch_state=exc.dispatch_state,
                driver_detail=exc.driver_detail,
            )
        except Exception as exc:
            if session is not None and session.cancelled:
                return result_envelope(
                    action=raw_action or "unknown",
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
            logger.exception("Windows Computer Use authority failed for action %s", raw_action)
            # A minimized target is a repairable window state, not a backend
            # failure; keep its cause so the hint names the restore action.
            from .observation_capture import WindowMinimized
            return backend_error(
                action=raw_action or "unknown",
                session=session,
                outcome_unknown=False,
                cause="window_minimized" if isinstance(exc, WindowMinimized) else "runtime_failure",
            )

    @staticmethod
    def _audit_refusal(
        action: str,
        error: ComputerUseErrorContract,
        session: ComputerUseSession | None,
        request: ComputerUseActionRequest | None,
        config: ComputerUseConnectorConfig | None,
    ) -> None:
        """One audit record for a refused call, with the target's measured
        identity when the call named one (``decision_audit`` keeps only
        classification, tier, mandatory and controller decisions)."""
        try:
            identity, kind = None, "none"
            if session is not None and request is not None:
                window = session.windows.get(str(request.window_ref or session.active_window_ref or ""))
                app = session.apps.get(str(request.app_ref or ""))
                if window is not None:
                    identity, kind = window.identity, ("element" if request.element_ref else "window")
                elif app is not None:
                    identity, kind = app.identity, "app"
            decision_audit.record_refusal(
                action=action, error=error, config=config, identity=identity, target_kind=kind,
            )
        except Exception:
            # The audit never changes the result.
            logger.warning("Computer Use decision audit failed", exc_info=True)

    @staticmethod
    def _session_inactive_error(
        policy_config: ComputerUseConnectorConfig | None, *, previously_ended: bool = False,
    ) -> ComputerUsePolicyError:
        grant = access_grants.access_mode_of(policy_config) == "grant"
        return ComputerUsePolicyError(
            ComputerUseErrorCode.SESSION_INACTIVE,
            "No Computer Use session is active for this KAIT session; nothing was done.",
            hint=(
                ("The previous Computer Use session ended with verified cleanup. " if previously_ended else "")
                + "Call computer_use with action=start first"
                + (
                    ", then list_apps and request_access for the apps you need (the owner approves them)."
                    if grant
                    else "."
                )
            ),
            details={"cause": "session_ended" if previously_ended else "session_not_started"},
        )

    @staticmethod
    def _policy_snapshot(
        request: ComputerUseActionRequest,
        context: dict[str, Any] | None,
    ) -> ComputerUseConnectorConfig | None:
        """Parse the handler's per-call policy snapshot once; never default it.

        Missing or partial snapshots refuse every non-stop action: typed
        defaults would silently undo whatever the owner narrowed. A stop never
        needs the snapshot, so it returns None for a stop without one.
        """
        raw = context.get(COMPUTER_USE_POLICY_CONTEXT_KEY) if isinstance(context, dict) else None
        stop = request.action in COMPUTER_USE_STOP_ACTIONS
        if not isinstance(raw, Mapping) or not _POLICY_SNAPSHOT_FIELDS <= set(raw):
            if stop:
                return None
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.POLICY_UNAVAILABLE,
                "The Computer Use connector policy is unavailable for this call; nothing was done.",
                hint="Retry the action. status, cancel, end and input release keep working.",
                # The store can come back: the same call may succeed later.
                retryable=True,
                details={
                    "cause": "policy_snapshot_missing" if raw is None else "policy_snapshot_invalid",
                },
            )
        config = parse_computer_use_config(dict(raw))
        if not config.enabled and not stop:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.POLICY_DENIED,
                "The Computer Use connector is disabled.",
                details={"cause": "connector_disabled"},
            )
        return config

    async def _end_session_disabled_by_snapshot(
        self,
        refused: ComputerUsePolicyError,
        context: dict[str, Any],
    ) -> ComputerUsePolicyError:
        """End the caller's own session after a snapshot that disables the connector.

        Uses the ordinary ``end`` (signal, remote owner, lock, full cleanup), so
        only this user's session for this KAIT session is touched. The refusal
        says whether a session was ended.
        """
        try:
            ended = await self.execute({"action": "end"}, context=dict(context))
        except Exception:
            logger.warning("Ending a session its policy snapshot disabled failed", exc_info=True)
            return refused
        if not (ended.get("ok") is True and ended.get("status") == "ended" and ended.get("session")):
            return refused
        return ComputerUsePolicyError(
            ComputerUseErrorCode.POLICY_DENIED,
            "The Computer Use connector is disabled; this KAIT session's Computer Use session was ended.",
            details={"cause": "connector_disabled", "session_ended": True},
        )

    def _signal_session_end(
        self,
        user_id: str,
        kait_session_id: str,
        action: ComputerUseAction,
    ) -> ComputerUseSession | None:
        """Mark this KAIT session's local session cancelled; return it, if any."""
        session = self._sessions.get(user_id)
        if session is not None and session.kait_session_id == kait_session_id:
            self._mark_cancelled(session, f"{action.value}_action")
            return session
        return None

    async def _dispatch_session_end_to_remote_owner(
        self,
        *,
        payload: dict[str, Any],
        request: ComputerUseActionRequest,
        user_id: str,
        kait_session_id: str,
        context: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Send a cancel/end for a session another live owner holds, now.

        Returns None when the session is (or may become) local: that path
        signals locally and cleans up inside the user lock. A forwarded call is
        already at its owner and is never forwarded again from here.
        """
        if context.get("_computer_use_owner_forwarded"):
            return None
        local = self._sessions.get(user_id)
        if local is not None and local.kait_session_id == kait_session_id:
            return None
        try:
            record = await owner_runtime.await_owner_step(
                self._owner_registry.lookup(user_id, kait_session_id),
                timeout=owner_runtime.stop_redis_step_seconds(),
                label="stop owner lookup",
            )
        except TimeoutError:
            logger.warning("Computer Use %s: the owner lookup did not answer in time", request.action.value)
            return self._owner_blocked_result(
                action=request.action.value,
                lifecycle_state="unknown",
                cleanup_pending=False,
            )
        if (
            record is None
            or record.owner_id == self._owner_id
            or record.state == "ended"
            or not record.lease_current
        ):
            return None
        return await self._dispatch_nonlocal(
            payload=payload,
            request=request,
            user_id=user_id,
            kait_session_id=kait_session_id,
            context=context,
        )

    async def _close_after_task_cancel(self, user_id: str, kait_session_id: str) -> None:
        session = self._sessions.get(user_id)
        if session is None or session.kait_session_id != kait_session_id:
            return
        self._mark_cancelled(session, "task_cancelled")
        cleanup = asyncio.ensure_future(self._force_close(session))
        try:
            # A repeated cancellation interrupts only this wait; the cleanup
            # task keeps running to the end.
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            logger.warning("Computer Use cleanup continues after a repeated cancellation")
        except Exception:
            logger.warning("Computer Use cleanup after task cancellation failed", exc_info=True)

    async def _stop_local_session(
        self,
        request: ComputerUseActionRequest,
        session: ComputerUseSession,
        *,
        payload: dict[str, Any],
        user_id: str,
        kait_session_id: str,
        context: dict[str, Any],
        physical_stop: bool | None,
    ) -> dict[str, Any]:
        """A stop on this process's own session: its local effect before Redis.

        ``cancel`` already stopped the session physically before the user lock
        (``physical_stop``); ``end`` ends it gracefully here and a release
        releases the held input here, both with no Redis call. Only then the
        ownership check and the lifecycle record, each bounded. A record that
        could not be published is reported (``cleanup_complete=false``, cause
        ``cleanup_record_unpublished``), never waited on; the session stays
        until a later stop, start or owner kill publishes it. Ownership held by
        another process sends the stop there, as before.
        """
        action = request.action
        released: dict[str, Any] | None = None
        if action is ComputerUseAction.CANCEL:
            if physical_stop is None:
                physical_stop = await self._force_close_physical(session)
        elif action is ComputerUseAction.END:
            physical_stop = await self._cleanup_physical(session, graceful=True)
        elif action in COMPUTER_USE_RELEASE_ACTIONS:
            released = await self._dispatch(
                request,
                user_id=user_id,
                kait_session_id=kait_session_id,
                context=context,
            )
        admitted = await self._admit_local_session_for_stop(
            session,
            allow_cleanup_pending=action in COMPUTER_USE_SESSION_END_ACTIONS,
        )
        if admitted is False:
            return await self._dispatch_nonlocal(
                payload=payload,
                request=request,
                user_id=user_id,
                kait_session_id=kait_session_id,
                context=context,
            )
        if action in COMPUTER_USE_SESSION_END_ACTIONS:
            physical_complete = bool(physical_stop)
            if admitted is None:
                # Redis did not answer: the physical stop stands, the record
                # waits for a later stop, start or kill.
                session.cleanup_complete = False
                complete = False
            elif action is ComputerUseAction.CANCEL:
                complete = await self._finish_force_close(session, physical_complete)
            else:
                complete = await self._finish_cleanup(session, physical_complete, remove=True)
            return self._session_end_result(
                action,
                session,
                physical_complete=physical_complete,
                complete=complete,
            )
        if released is not None:
            return released
        if admitted is None:
            return self._owner_blocked_result(
                action=action.value,
                lifecycle_state="unknown",
                cleanup_pending=False,
            )
        return await self._dispatch(
            request,
            user_id=user_id,
            kait_session_id=kait_session_id,
            context=context,
        )

    async def _admit_local_session_for_stop(
        self,
        session: ComputerUseSession,
        *,
        allow_cleanup_pending: bool,
    ) -> bool | None:
        """Whether this owner may still act for its session; None if Redis did not answer.

        Bounded like every stop-path Redis step. A lost ownership fences the
        local session, as for any action.
        """
        return await self._admit_local_session(
            session,
            allow_cleanup_pending=allow_cleanup_pending,
            allow_expired_local_cleanup=allow_cleanup_pending,
            label="stop owner admission",
        )

    @staticmethod
    def _session_end_result(
        action: ComputerUseAction,
        session: ComputerUseSession,
        *,
        physical_complete: bool,
        complete: bool,
    ) -> dict[str, Any]:
        if not complete:
            return backend_error(
                action=action.value,
                session=session,
                outcome_unknown=False,
                # Physically stopped but not recorded is not a native failure.
                cause=(
                    "cleanup_record_unpublished"
                    if physical_complete
                    else "native_cleanup_incomplete"
                ),
                cleanup_complete=False,
            )
        if action is ComputerUseAction.CANCEL:
            return result_envelope(
                action="cancel",
                status="cancelled",
                ok=True,
                summary="Windows Computer Use was cancelled and its backend was closed.",
                session=session,
                verification={"cleanup_complete": True},
            )
        return result_envelope(
            action="end",
            status="ended",
            ok=True,
            summary="Windows Computer Use ended and released its native backend.",
            session=session,
            verification={"cleanup_complete": True},
        )

    @staticmethod
    def _note_activity(
        session: ComputerUseSession,
        policy_config: ComputerUseConnectorConfig | None,
    ) -> None:
        if policy_config is not None:
            # The owner's latest setting applies from the next call on.
            session.idle_timeout_seconds = policy_config.idle_timeout_seconds
        session.touch_activity()

    async def _ensure_owner_registered(self) -> None:
        if self._owner_registered:
            return
        try:
            # Bounded like every registry step: a Redis that does not answer
            # is reported (retryable); the registration finishes in the
            # background and a later call finds it done.
            await owner_runtime.await_owner_step(
                self._owner_registry.register_owner(
                    self._owner_id,
                    self.execute,
                    fence_handler=self._fence_stale_local_session,
                    terminate_handler=self._terminate_all_local_sessions,
                ),
                timeout=owner_runtime.stop_redis_step_seconds(),
                label="owner registration",
            )
        except TimeoutError:
            raise self._registry_timeout_error() from None
        except RuntimeError as exc:
            if str(exc) not in {"computer_use_owner_redis_required", "computer_use_owner_coordination_unavailable"}:
                raise
            raise ComputerUseContractError(
                ComputerUseErrorCode.OWNER_UNAVAILABLE,
                "Windows Computer Use could not open its durable owner coordination store.",
                hint="Check access to the KAIT application data directory before starting a Computer Use session.",
                retryable=True,
                details={"cause": "redis_required" if str(exc) == "computer_use_owner_redis_required" else "coordination_unavailable"},
            ) from exc
        self._owner_registered = True

    @staticmethod
    def _registry_timeout_error() -> ComputerUseContractError:
        return ComputerUseContractError(
            ComputerUseErrorCode.OWNER_UNAVAILABLE,
            "The Computer Use owner registry did not answer in time; nothing was done.",
            hint="Retry shortly. status, cancel and end keep working.",
            retryable=True,
            details={"cause": "owner_registry_timeout"},
        )

    async def _terminate_all_local_sessions(
        self,
        reason: str,
        *,
        user_id: str | None = None,
    ) -> dict[str, int]:
        """Owner kill (emergency stop): end every local session now.

        ``user_id`` limits it to that user's session. Same fail-safe path as a
        physical Esc, without taking the user lock, so a long or hung action
        cannot delay it: every session is signalled first, then all are
        force-closed together (one stuck close never delays another session's
        stop). A close still running from an earlier pass is joined, never
        repeated. A session whose start is still in flight is counted as
        ``starting``: that start refuses itself when its driver call returns.
        """
        scope = None if user_id is None else str(user_id)
        sessions = [
            session
            for session in tuple(self._sessions.values())
            if scope is None or session.user_id == scope
        ]
        starting = sum(1 for owner in self._starts_in_flight.values() if scope is None or owner == scope)
        for session in sessions:
            self._mark_cancelled(session, "owner_terminate")
        closed_all = await asyncio.gather(*(self._owner_kill_close(session, reason) for session in sessions))
        ended = incomplete = 0
        for session, closed in zip(sessions, closed_all):
            if session.public_session_id in self._starting_public_ids:
                continue  # counted under "starting"
            if closed:
                ended += 1
            else:
                incomplete += 1
        return {"ended": ended, "cleanup_incomplete": incomplete, "starting": starting}

    async def _owner_kill_close(self, session: ComputerUseSession, reason: str) -> bool:
        key = session.public_session_id
        close = self._owner_kill_closes.get(key)
        if close is None:
            close = asyncio.ensure_future(self._force_close(session))
            self._owner_kill_closes[key] = close

            def forget(done: asyncio.Future[bool], key: str = key) -> None:
                if self._owner_kill_closes.get(key) is done:
                    self._owner_kill_closes.pop(key, None)
                error = None if done.cancelled() else done.exception()
                if error is not None:
                    logger.warning(
                        "Computer Use owner kill cleanup failed",
                        exc_info=(type(error), error, error.__traceback__),
                    )

            close.add_done_callback(forget)
        try:
            # A cancelled kill caller never interrupts the close itself.
            return bool(await asyncio.shield(close))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Computer Use owner kill cleanup failed (%s)", reason)
            return False

    async def _fence_stale_local_session(
        self,
        user_id: str,
        kait_session_id: str,
    ) -> bool:
        session = self._sessions.get(user_id)
        if session is None or session.kait_session_id != kait_session_id:
            return True
        self._mark_cancelled(session, "owner_authority_lost")
        # Reuse the complete, deduplicated close. Losing admission must not
        # orphan the adapter, native worker or failed durable publication.
        # Publication is generation/recovery fenced by the existing registry.
        return await self._owner_kill_close(session, "owner_authority_lost")

    async def _admit_local_session(
        self,
        session: ComputerUseSession,
        *,
        allow_cleanup_pending: bool = False,
        allow_expired_local_cleanup: bool = False,
        label: str = "owner admission",
    ) -> bool | None:
        """Whether this owner may still act for its local session.

        True: admitted. False: ownership is lost (the local session is fenced).
        None: the owner registry did not answer within the bound of a stop's
        Redis read; the step keeps running in the background and the caller
        reports a retryable ``owner_unavailable`` instead of waiting (every
        call, stop or not, holds the user lock while it waits here).
        """
        try:
            admitted = await owner_runtime.await_owner_step(
                self._owner_registry.admit_execution(
                    session.user_id,
                    session.kait_session_id,
                    owner_id=session.owner_id,
                    owner_boot_id=session.owner_boot_id,
                    generation=session.owner_generation,
                    allow_cleanup_pending=allow_cleanup_pending,
                    allow_expired_local_cleanup=allow_expired_local_cleanup,
                ),
                timeout=owner_runtime.stop_redis_step_seconds(),
                label=label,
            )
        except TimeoutError:
            logger.warning(
                "Computer Use session %s: the owner registry did not answer in time (%s)",
                session.public_session_id,
                label,
            )
            return None
        if admitted is not None:
            return True
        await self._fence_stale_local_session(
            session.user_id,
            session.kait_session_id,
        )
        return False

    async def _lookup_owner_with_durable_proof(
        self,
        user_id: str,
        kait_session_id: str,
    ) -> tuple[SessionOwnershipRecord | None, bool]:
        """Only the lifecycle registry may issue an authoritative lookup receipt."""
        return await self._owner_registry.lookup_with_durable_proof(user_id, kait_session_id)

    @staticmethod
    async def _stop_bounded(stop: bool, awaitable: Any, *, timeout: float, label: str) -> Any:
        """Await a registry step; on a stop's path at most ``timeout`` s (TimeoutError)."""
        if not stop:
            return await awaitable
        return await owner_runtime.await_owner_step(awaitable, timeout=timeout, label=label)

    async def _dispatch_nonlocal(
        self,
        *,
        payload: dict[str, Any],
        request: ComputerUseActionRequest,
        user_id: str,
        kait_session_id: str,
        context: dict[str, Any],
        policy_config: ComputerUseConnectorConfig | None = None,
    ) -> dict[str, Any]:
        # No call waits on a hung Redis here: the lookup is bounded like every
        # stop-path Redis step and recovery like the owner kill's remote
        # cancel, for every action. Forwarding is bounded only for a stop (a
        # forwarded action keeps its own RPC timeout). Past a bound it is
        # reported (retryable), not awaited.
        stop = request.action in COMPUTER_USE_STOP_ACTIONS
        try:
            record, durable_lookup_complete = await owner_runtime.await_owner_step(
                self._lookup_owner_with_durable_proof(user_id, kait_session_id),
                timeout=owner_runtime.stop_redis_step_seconds(),
                label="owner lookup",
            )
            if record is not None and not record.lease_current and record.state != "ended":
                record = await owner_runtime.await_owner_step(
                    self._owner_registry.recover_expired_owner(record),
                    timeout=owner_runtime.stop_forward_bound_seconds(),
                    label="owner recovery",
                )
        except TimeoutError:
            logger.warning("Computer Use %s: the owner registry did not answer in time", request.action.value)
            return self._owner_blocked_result(
                action=request.action.value,
                lifecycle_state="unknown",
                cleanup_pending=False,
            )

        if (
            record is None
            and durable_lookup_complete
            and request.action is ComputerUseAction.STATUS
        ):
            return result_envelope(
                action="status",
                status="inactive",
                ok=True,
                summary="No Windows Computer Use session is registered for this KAIT session.",
                verification={
                    "session_record_present": False,
                    "durable_lookup_complete": True,
                },
                access=await self._inactive_access_summary(user_id, kait_session_id),
            )

        verified_ended = (
            record is not None and record.state == "ended" and record.cleanup_complete is True
        )
        if request.action in COMPUTER_USE_RELEASE_ACTIONS and (
            verified_ended or (record is None and durable_lookup_complete)
        ):
            # A release is a stop: it never starts a session, and with no
            # session anywhere there is no session-owned input to release.
            return result_envelope(
                action=request.action.value,
                status="inactive",
                ok=True,
                summary="No Computer Use session holds input for this KAIT session; nothing was released.",
                dispatch_state="not_dispatched",
                input_state={"held_count": 0, "release_complete": True},
                observation_state="not_requested",
                verification=(
                    {"cleanup_complete": True}
                    if verified_ended
                    else {"session_record_present": False, "durable_lookup_complete": True}
                ),
            )

        if record is not None and record.state == "ended" and record.cleanup_complete is True:
            if request.action is ComputerUseAction.STATUS:
                return result_envelope(
                    action="status",
                    status="inactive",
                    ok=True,
                    summary="Windows Computer Use is inactive; native cleanup was previously verified.",
                    verification={"cleanup_complete": True},
                )
            if request.action is ComputerUseAction.END:
                return result_envelope(
                    action="end",
                    status="ended",
                    ok=True,
                    summary="Windows Computer Use is already ended and native cleanup is verified.",
                    verification={"cleanup_complete": True},
                )
            if request.action is ComputerUseAction.CANCEL:
                return result_envelope(
                    action="cancel",
                    status="inactive",
                    ok=True,
                    summary="Windows Computer Use is already inactive and native cleanup is verified.",
                    verification={"cleanup_complete": True},
                )
            raise self._session_inactive_error(policy_config, previously_ended=True)

        if record is not None and record.owner_id != self._owner_id and record.lease_current:
            try:
                forwarded = await self._stop_bounded(
                    stop,
                    self._owner_registry.forward(record, payload, context),
                    timeout=owner_runtime.stop_forward_bound_seconds(),
                    label="stop forward",
                )
            except TimeoutError:
                logger.warning("Computer Use %s: the owning process did not answer in time", request.action.value)
                forwarded = None
            if forwarded is not None:
                return forwarded

        lifecycle_state = record.state if record is not None else "unknown"
        return self._owner_blocked_result(
            action=request.action.value,
            lifecycle_state=lifecycle_state,
            cleanup_pending=(
                record is not None and record.state == "cleanup_pending"
            ),
        )

    def _owner_blocked_result(
        self,
        *,
        action: str,
        lifecycle_state: str,
        cleanup_pending: bool,
    ) -> dict[str, Any]:
        return error_envelope(
            action=action,
            status="blocked",
            error=ComputerUseErrorContract(
                code=(
                    ComputerUseErrorCode.CLEANUP_PENDING
                    if cleanup_pending
                    else ComputerUseErrorCode.OWNER_UNAVAILABLE
                ),
                message="Windows Computer Use ownership or native cleanup could not be verified.",
                hint="Retry status, cancel, or end after the owning worker recovers; do not start another session while cleanup is pending.",
                retryable=True,
                details={
                    "cause": "owner_unavailable",
                    "lifecycle_state": lifecycle_state,
                },
            ),
            verification={"cleanup_complete": False},
        )

    async def _publish_session_record(
        self,
        session: ComputerUseSession,
        *,
        state: str,
        cleanup_complete: bool | None,
        cleanup_error: str | None = None,
    ) -> bool:
        ownership = getattr(session.adapter, "ownership_metadata", None)
        metadata = ownership() if callable(ownership) else {}
        process_identity = metadata.get("process_identity") if isinstance(metadata, dict) else None
        windows_job_authority = (
            metadata.get("windows_job_authority")
            if isinstance(metadata, dict)
            else None
        )
        manager_generation = metadata.get("manager_generation") if isinstance(metadata, dict) else None
        startup_outcome = owner_runtime.normalize_computer_use_startup_outcome(
            metadata.get("startup_outcome") if isinstance(metadata, dict) else None
        )
        resource_conflict = startup_outcome is not None and any(
            value is not None
            for value in (
                process_identity,
                windows_job_authority,
                manager_generation,
            )
        )
        active_outcome_conflict = startup_outcome is not None and state == "active"
        metadata_conflict = resource_conflict or active_outcome_conflict
        if resource_conflict:
            cleanup_error = "startup_outcome_resource_conflict"
        elif active_outcome_conflict:
            cleanup_error = "startup_outcome_active_state_conflict"
        record_kwargs: dict[str, Any] = {
            "user_id": session.user_id,
            "kait_session_id": session.kait_session_id,
            "public_session_id": session.public_session_id,
            "driver_session_id": session.driver_session_id,
            "owner_id": session.owner_id,
            "owner_pid": os.getpid(),
            "owner_boot_id": session.owner_boot_id,
            "generation": session.owner_generation,
            "state": "cleanup_pending" if metadata_conflict else state,
            "cleanup_complete": False if metadata_conflict else cleanup_complete,
            "lease_expires_at": time.time(),
            "updated_at": time.time(),
            "process_identity": (
                dict(process_identity) if isinstance(process_identity, dict) else None
            ),
            "windows_job_authority": (
                dict(windows_job_authority)
                if isinstance(windows_job_authority, dict)
                else None
            ),
            "manager_generation": (
                int(manager_generation)
                if isinstance(manager_generation, int)
                and not isinstance(manager_generation, bool)
                else None
            ),
            "cleanup_error": cleanup_error,
            "startup_outcome": startup_outcome,
            "host_id": session.host_id,
            "ai_instance_id": session.ai_instance_id,
            "started_at": session.started_at,
            "supervisor_identity": (
                dict(session.supervisor_identity) if session.supervisor_identity else None
            ),
            "native_activation_owner_identity": session.native_activation_owner_identity,
        }
        record = SessionOwnershipRecord(**record_kwargs)
        if state == "active":
            updated = await self._owner_registry.update(record)
        else:
            # A cleanup record (stop, Esc, idle end, kill, failed start) never
            # holds its caller on a hung Redis: past the bound it counts as
            # unpublished and the write finishes in the background.
            try:
                updated = await owner_runtime.await_owner_step(
                    self._owner_registry.update(record),
                    timeout=owner_runtime.stop_redis_step_seconds(),
                    label="cleanup record",
                )
            except TimeoutError:
                logger.warning(
                    "Computer Use cleanup record for session %s was not published in time",
                    session.public_session_id,
                )
                return False
        return updated and not metadata_conflict

    async def _dispatch(
        self,
        request: ComputerUseActionRequest,
        *,
        user_id: str,
        kait_session_id: str,
        context: dict[str, Any],
        policy_config: ComputerUseConnectorConfig | None = None,
    ) -> dict[str, Any]:
        action = request.action
        if action is ComputerUseAction.START:
            return await self._start(
                request,
                user_id=user_id,
                kait_session_id=kait_session_id,
                context=context,
                policy_config=policy_config,
            )
        if action is ComputerUseAction.STATUS:
            return await self._status(user_id=user_id, kait_session_id=kait_session_id)
        if action is ComputerUseAction.CANCEL:
            return await self._cancel(user_id=user_id, kait_session_id=kait_session_id)
        if action is ComputerUseAction.END:
            return await self._end(user_id=user_id, kait_session_id=kait_session_id)

        session = self._require_session(user_id, kait_session_id)
        self._require_visible_control(session)
        if action in COMPUTER_USE_RELEASE_ACTIONS:
            return await self._release_visible(request, session=session)
        # Stops are not activity: only an admitted action keeps a session alive.
        self._note_activity(session, policy_config)
        # This call's policy snapshot and calling AI, for every decision the
        # call makes (discovery filters, grants, tiers, credential fields).
        # Calls on one session are serialized by the user lock; nothing
        # outside a call sees them.
        session.call_policy = policy_config
        session.call_ai_instance_id = _context_ai_instance(context)
        if policy_config is not None:
            session.access_mode = access_grants.access_mode_of(policy_config)
        # Grants approved under a wider policy than this call's are gone
        # before anything is judged.
        dropped = access_grants.drop_narrowed_grants(session, policy_config)
        if dropped:
            decision_audit.record_grants(
                outcome="grants_dropped", config=policy_config, count=dropped, reason="policy_narrowed",
            )
        try:
            return await self._dispatch_session_action(
                request,
                session=session,
                context=context,
            )
        finally:
            session.call_policy = None
            session.call_ai_instance_id = None
            session.touch_activity()

    async def _dispatch_session_action(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        action = request.action
        await self._update_indicator_operator(session, context)
        self._require_visible_control(session)
        refresh_error = await self._refresh_driver_session_if_due(
            session,
            action=action.value,
        )
        if refresh_error is not None:
            return refresh_error
        if action is ComputerUseAction.LIST_APPS:
            return await self._list_apps(request, session=session)
        if action is ComputerUseAction.REQUEST_ACCESS:
            return await self._request_access(request, session=session)
        if action is ComputerUseAction.LIST_WINDOWS:
            return await self._list_windows(request, session=session)
        if action is ComputerUseAction.LAUNCH:
            return await self._launch(request, session=session, context=context)
        if action is ComputerUseAction.ACTIVATE_WINDOW:
            return await self._activate_window(request, session=session)
        if action is ComputerUseAction.OBSERVE:
            return await self._observe(request, session=session, context=context)
        if action is ComputerUseAction.SCREEN:
            return await self._screen(request, session=session, context=context)
        if action is ComputerUseAction.CLICK_SCREEN:
            return await self._click_screen(request, session=session, context=context)
        if action.value == "zoom":
            return await self._zoom(request, session=session)
        if action is ComputerUseAction.WAIT:
            return await self._wait(request, session=session)
        return await self._input(
            request,
            session=session,
            context=context,
        )

    @staticmethod
    def _operator_visual_identity(context: dict[str, Any]) -> dict[str, Any] | None:
        from kait_os_main.core.ai_identity.visual_identity import resolve_operator_visual_identity
        # Graph runtime -> HandlerContext -> signed owner RPC supplies this exact
        # AIInstance anchor. Never infer it from processor/session/user ownership.
        ai_id = context.get("ai_instance_id")
        if not isinstance(ai_id, str) or not ai_id.strip(): return None
        return resolve_operator_visual_identity(operator_kind="ai", operator_ai_id=ai_id).identity

    async def _update_indicator_operator(self, session: ComputerUseSession, context: dict[str, Any]) -> None:
        setter = getattr(session.indicator, "set_visual_identity", None)
        if setter is not None:
            try:
                # Native owner waits for its rendering thread. Do not block the
                # authority event loop or physical-Esc cancellation callback.
                await asyncio.to_thread(setter, self._operator_visual_identity(context))
            except Exception:
                self._mark_cancelled(session, "indicator_update_failed")
                await self._force_close(session)
                raise

    async def _start(
        self,
        request: ComputerUseActionRequest,
        *,
        user_id: str,
        kait_session_id: str,
        context: dict[str, Any],
        policy_config: ComputerUseConnectorConfig | None = None,
    ) -> dict[str, Any]:
        if self._host_platform is None or self._host is None:
            raise ComputerUseContractError(
                ComputerUseErrorCode.UNSUPPORTED_PLATFORM,
                "Windows Computer Use is available only on Windows.",
            )
        # Read before anything is awaited: an owner kill after this point is
        # seen when the new session would otherwise be published.
        kill_epoch = self._owner_registry.owner_kill_epoch(user_id)
        await self._refuse_start_inside_owner_stop_fence(user_id)
        assert_windows_computer_use_action_allowed(
            request, self._policy, config=policy_config, limits=self._limits,
        )
        # Mandatory: an elevated or UI-access controller would drive elevated
        # windows past UIPI. The backend is checked here; the Cua driver right
        # after it starts; the release supervisor when it starts.
        self._assert_controller_not_elevated(os.getpid(), controller="backend")

        previous = self._sessions.get(user_id)
        if (
            previous is not None
            and previous.kait_session_id == kait_session_id
            and previous.active
            and not previous.cancelled
            and getattr(previous.indicator, "is_active", False)
        ):
            self._note_activity(previous, policy_config)
            await self._update_indicator_operator(previous, context)
            refresh_error = await self._refresh_driver_session_if_due(
                previous,
                action="start",
            )
            if refresh_error is not None:
                return refresh_error
            return result_envelope(
                action="start",
                status="active",
                ok=True,
                summary="Windows Computer Use is already active for this KAIT session.",
                session=previous,
            )
        if previous is not None and previous.kait_session_id != kait_session_id:
            # This host is held by this user's other KAIT session: it keeps
            # the host (no preemption) until it ends.
            raise self._computer_busy_error(previous, user_id=user_id)
        if previous is not None:
            # This KAIT session's own earlier session, no longer usable: its
            # cleanup is finished before a new one starts.
            cleanup_complete = await self._cleanup(
                previous,
                graceful=False,
                remove=True,
            )
            if not cleanup_complete:
                return self._owner_blocked_result(
                    action="start",
                    lifecycle_state="cleanup_pending",
                    cleanup_pending=True,
                )

        public_session_id = f"cus_{uuid4().hex}"
        start_token = object()
        self._starts_in_flight[start_token] = user_id
        self._starting_public_ids.add(public_session_id)
        try:
            return await self._start_new_session(
                user_id=user_id,
                kait_session_id=kait_session_id,
                context=context,
                policy_config=policy_config,
                public_session_id=public_session_id,
                kill_epoch=kill_epoch,
            )
        finally:
            self._starts_in_flight.pop(start_token, None)
            self._starting_public_ids.discard(public_session_id)

    async def _start_new_session(
        self,
        *,
        user_id: str,
        kait_session_id: str,
        context: dict[str, Any],
        policy_config: ComputerUseConnectorConfig | None,
        public_session_id: str,
        kill_epoch: int,
    ) -> dict[str, Any]:
        driver_session_id = f"kait_{uuid4().hex}"
        owner_generation = time.time_ns()
        ai_instance_id = _context_ai_instance(context)
        started_at = time.time()
        starting_record = SessionOwnershipRecord(
            user_id=user_id,
            kait_session_id=kait_session_id,
            public_session_id=public_session_id,
            driver_session_id=driver_session_id,
            owner_id=self._owner_id,
            owner_pid=os.getpid(),
            owner_boot_id=self._host.boot_id,
            generation=owner_generation,
            state="starting",
            cleanup_complete=None,
            lease_expires_at=time.time(),
            updated_at=time.time(),
            # The host lease is taken with the session record, atomically.
            host_id=self._host.host_id,
            ai_instance_id=ai_instance_id,
            started_at=started_at,
        )
        claimed, existing = await self._bounded_claim(starting_record)
        if not claimed and existing is not None and not existing.lease_current:
            # A crashed holder (this KAIT session's own, or the host's): its
            # recovery proves the cleanup (release supervisor included) first.
            try:
                existing = await owner_runtime.await_owner_step(
                    self._owner_registry.recover_expired_owner(existing),
                    timeout=owner_runtime.stop_forward_bound_seconds(),
                    label="owner recovery",
                )
            except TimeoutError:
                raise self._registry_timeout_error() from None
            if existing.state == "ended" and existing.cleanup_complete is True:
                claimed, existing = await self._bounded_claim(starting_record)
        if not claimed:
            if existing is not None and (existing.user_id, existing.kait_session_id) != (
                user_id,
                kait_session_id,
            ):
                raise self._computer_busy_error(existing, user_id=user_id)
            if (
                existing is not None
                and existing.owner_id != self._owner_id
                and existing.lease_current
            ):
                forwarded = await self._owner_registry.forward(
                    existing,
                    {"action": "start"},
                    context,
                )
                if forwarded is not None:
                    return forwarded
            return self._owner_blocked_result(
                action="start",
                lifecycle_state=(existing.state if existing is not None else "unknown"),
                cleanup_pending=(
                    existing is not None
                    and existing.state == "cleanup_pending"
                ),
            )

        try:
            adapter = self._adapter_factory(user_id=user_id)
            if inspect.isawaitable(adapter):
                adapter = await adapter
        except (Exception, asyncio.CancelledError) as exc:
            await self._owner_registry.update(
                replace(
                    starting_record,
                    state="cleanup_pending",
                    cleanup_complete=False,
                    cleanup_error=f"adapter_factory_failed:{str(exc)[:440]}",
                )
            )
            raise
        # An owner kill while the backend was being created: stop here, before
        # the indicator shows or a driver session exists.
        interrupted = await self._owner_kill_interruption(user_id, kill_epoch)
        if interrupted is not None:
            await self._abandon_start_before_session(starting_record, adapter)
            raise interrupted
        loop = asyncio.get_running_loop()
        holder: dict[str, ComputerUseSession] = {}

        def on_escape() -> None:
            def cancel_on_loop() -> None:
                live = holder.get("session")
                if live is None:
                    return
                self._mark_cancelled(live, "physical_escape")
                asyncio.create_task(self._force_close(live))

            loop.call_soon_threadsafe(cancel_on_loop)

        identity = self._operator_visual_identity(context)
        indicator = self._indicator_factory(on_escape=on_escape, **(
            {"visual_identity": identity} if identity is not None else {}))
        session = ComputerUseSession(
            user_id=user_id,
            kait_session_id=kait_session_id,
            public_session_id=public_session_id,
            driver_session_id=driver_session_id,
            adapter=adapter,
            indicator=indicator,
            owner_id=self._owner_id,
            owner_boot_id=self._host.boot_id,
            owner_generation=owner_generation,
            idle_timeout_seconds=(
                policy_config.idle_timeout_seconds if policy_config is not None else None
            ),
            host_id=self._host.host_id,
            ai_instance_id=ai_instance_id,
            started_at=started_at,
            access_mode=access_grants.access_mode_of(policy_config),
        )
        holder["session"] = session
        self._sessions[user_id] = session
        self._cancel_events[public_session_id] = asyncio.Event()
        try:
            indicator.start()
            started = await adapter.call_tool(
                "start_session",
                {"session": driver_session_id, "capture_scope": "window"},
            )
            if started.is_error or started.structured_content.get("effective_scope") not in {
                None,
                "window",
            }:
                raise RuntimeError("Cua Driver rejected the window-only session")
            session.touch_driver_session()
            driver_pid = _driver_process_pid(adapter)
            if driver_pid is not None or isinstance(adapter, CuaDriverMCPAdapter):
                # The real driver must report its process; a missing pid is
                # an unmeasured controller and refuses like an elevated one.
                self._assert_controller_not_elevated(driver_pid, controller="driver")
        except (Exception, asyncio.CancelledError) as exc:
            # A cancelled start must not leave the indicator or a session behind.
            self._mark_cancelled(
                session,
                "startup_cancelled" if isinstance(exc, asyncio.CancelledError) else "startup_failed",
            )
            await self._cleanup(session, graceful=False, remove=True)
            raise
        # The driver call can take long: an owner kill, a stop or a physical
        # Esc during it (the kill may already have force-closed this session)
        # means the session is refused and ended now, driver session included,
        # never published as active.
        await self._refuse_start_stopped_while_starting(session, kill_epoch)
        if not await self._publish_session_record(
            session,
            state="active",
            cleanup_complete=False,
        ):
            self._mark_cancelled(session, "owner_record_lost")
            await self._cleanup(session, graceful=False, remove=True)
            raise RuntimeError("Windows Computer Use owner record changed during startup")
        # A kill that landed while the active record was being written.
        await self._refuse_start_stopped_while_starting(session, kill_epoch, read_fence=False)
        self._start_driver_keepalive(session)
        self._start_session_watchdog(session)
        return result_envelope(
            action="start",
            status="active",
            ok=True,
            summary="Visible, Esc-cancellable Windows Computer Use is active.",
            session=session,
            driver=driver_summary(started),
        )

    def _assert_controller_not_elevated(self, pid: int | None, *, controller: str) -> None:
        privilege = self._host_platform.controller_privilege(pid)
        if privilege == CONTROLLER_ORDINARY:
            return
        raise ComputerUsePolicyError(
            ComputerUseErrorCode.POLICY_DENIED,
            (
                "Computer Use does not start while its own controller runs with "
                "administrator rights or UI access."
                if privilege == CONTROLLER_ELEVATED
                else "Computer Use does not start: its controller's privilege could not be measured."
            ),
            hint="Run KAIT without 'Run as administrator'. Nothing was controlled.",
            details={
                "cause": (
                    "controller_elevated" if privilege == CONTROLLER_ELEVATED
                    else "controller_privilege_unknown"
                ),
                "controller": controller,
            },
        )

    async def _bounded_claim(
        self,
        record: SessionOwnershipRecord,
    ) -> tuple[bool, SessionOwnershipRecord | None]:
        """Claim the session record and the host lease; bounded like every registry step.

        Past the bound the start is refused (retryable) and nothing starts. A
        claim that still succeeds later holds no resource, so it is ended at
        once (a verified end: the host lease is free again).
        """
        claim = asyncio.ensure_future(self._owner_registry.claim_start(record))
        try:
            return await owner_runtime.await_owner_step(
                claim,
                timeout=owner_runtime.stop_redis_step_seconds(),
                label="owner claim",
            )
        except TimeoutError:
            claim.add_done_callback(functools.partial(self._abandon_late_claim, record))
            raise self._registry_timeout_error() from None

    def _abandon_late_claim(self, record: SessionOwnershipRecord, claim: asyncio.Future[object]) -> None:
        if claim.cancelled() or claim.exception() is not None:
            return
        claimed, _existing = claim.result()
        if claimed:
            owner_runtime.keep_in_background(self._end_abandoned_claim(record), label="abandoned start")

    async def _end_abandoned_claim(self, record: SessionOwnershipRecord) -> None:
        ended = replace(record, state="ended", cleanup_complete=True, startup_outcome="not_created")
        for attempt in range(3):
            try:
                if await owner_runtime.await_owner_step(
                    self._owner_registry.update(ended),
                    timeout=owner_runtime.stop_redis_step_seconds(),
                    label="abandoned start",
                ):
                    return
            except TimeoutError:
                pass
            await asyncio.sleep(0.5 * (attempt + 1))
        logger.error("Computer Use could not end the record of a start that timed out in its claim")

    def _computer_busy_error(self, holder: object, *, user_id: str) -> ComputerUsePolicyError:
        return ComputerUsePolicyError(
            ComputerUseErrorCode.COMPUTER_BUSY,
            "This computer is in use by another KAIT session; it was not taken over. Nothing was started.",
            hint=(
                "Wait until that session ends (end, cancel, idle end or an emergency stop), "
                "then call start again."
            ),
            retryable=True,
            details={
                "cause": "computer_busy",
                "holder": access_grants.holder_summary(holder, user_id=user_id),
            },
        )

    async def _owner_kill_interruption(
        self,
        user_id: str,
        kill_epoch: int,
        *,
        read_fence: bool = True,
    ) -> ComputerUsePolicyError | None:
        """The refusal for a start an owner kill overtook, else None."""
        if read_fence:
            remaining = await self._owner_registry.start_fence_remaining(user_id)
            if remaining > 0:
                return self._owner_stop_fence_error(remaining)
        if self._owner_registry.owner_kill_epoch(user_id) != kill_epoch:
            return ComputerUsePolicyError(
                ComputerUseErrorCode.STOPPED,
                "The owner stopped Windows Computer Use while this session was starting; it was ended.",
                details={"cause": "owner_stop_during_start"},
            )
        return None

    async def _refuse_start_stopped_while_starting(
        self,
        session: ComputerUseSession,
        kill_epoch: int,
        *,
        read_fence: bool = True,
    ) -> None:
        interrupted = await self._owner_kill_interruption(
            session.user_id,
            kill_epoch,
            read_fence=read_fence,
        )
        if interrupted is None and (
            session.cancelled or self._sessions.get(session.user_id) is not session
        ):
            interrupted = ComputerUsePolicyError(
                ComputerUseErrorCode.STOPPED,
                "Windows Computer Use was stopped while this session was starting; it was ended.",
                details={"cause": "stopped_during_start"},
            )
        if interrupted is None:
            return
        self._mark_cancelled(session, "stopped_during_start")
        kill_close = self._owner_kill_closes.get(session.public_session_id)
        if kill_close is not None:
            # Let the kill's own close finish first; never two closes at once.
            with suppress(Exception):
                await asyncio.shield(kill_close)
        # Graceful: the driver session the start just created is ended too.
        await self._cleanup(session, graceful=True, remove=True)
        raise interrupted

    async def _abandon_start_before_session(
        self,
        starting_record: SessionOwnershipRecord,
        adapter: Any,
    ) -> None:
        cleanup_complete = True
        try:
            await adapter.close()
        except Exception:
            cleanup_complete = False
            logger.warning("Cua adapter close failed for a start an owner kill refused", exc_info=True)
        await self._owner_registry.update(
            replace(
                starting_record,
                state="ended" if cleanup_complete else "cleanup_pending",
                cleanup_complete=cleanup_complete,
                cleanup_error=None if cleanup_complete else "native_cleanup_incomplete",
            )
        )

    @staticmethod
    def _owner_stop_fence_error(remaining: float) -> ComputerUsePolicyError:
        wait_seconds = int(math.ceil(remaining))
        return ComputerUsePolicyError(
            ComputerUseErrorCode.OWNER_STOP_FENCE,
            "The owner just stopped Windows Computer Use; a new session cannot start yet.",
            hint=(
                f"Wait {wait_seconds} seconds before starting again. "
                "status, cancel and end keep working."
            ),
            retryable=True,
            details={"cause": "owner_emergency_stop", "retry_after_seconds": wait_seconds},
        )

    async def _refuse_start_inside_owner_stop_fence(self, user_id: str) -> None:
        """After an owner kill no new session starts for a short, bounded time."""
        remaining = await self._owner_registry.start_fence_remaining(user_id)
        if remaining > 0:
            raise self._owner_stop_fence_error(remaining)

    # --- access (status = list_granted_applications, request_access) -------------

    def _capability_summary(self) -> dict[str, object]:
        summary = getattr(self._host_platform, "capability_summary", None)
        try:
            return dict(summary()) if callable(summary) else {}
        except Exception:
            return {}

    def _session_access(self, session: ComputerUseSession) -> dict[str, object]:
        return access_grants.access_summary(
            session,
            lease={
                "holder": "this_session",
                "started_at": access_grants.holder_summary(
                    session, user_id=session.user_id
                ).get("started_at"),
            },
            capabilities=self._capability_summary(),
        )

    async def _inactive_access_summary(self, user_id: str, kait_session_id: str) -> dict[str, object]:
        """No session here: who holds this host, if anyone (bounded lookup)."""
        lease: dict[str, object] = {"holder": "none"}
        if self._host is not None:
            try:
                holder = await owner_runtime.await_owner_step(
                    self._owner_registry.lookup_host(self._host.host_id),
                    timeout=owner_runtime.stop_redis_step_seconds(),
                    label="host lookup",
                )
            except TimeoutError:
                holder, lease = None, {"holder": "unknown"}
            except Exception:
                logger.warning("Computer Use host lease lookup failed", exc_info=True)
                holder, lease = None, {"holder": "unknown"}
            if holder is not None:
                same = (holder.user_id, holder.kait_session_id) == (user_id, kait_session_id)
                lease = (
                    {"holder": "this_session"}
                    if same
                    else {"holder": "other_session", **access_grants.holder_summary(holder, user_id=user_id)}
                )
        return access_grants.access_summary(None, lease=lease, capabilities=self._capability_summary())

    async def _request_access(
        self,
        request: ComputerUseActionRequest,
        *,
        session: ComputerUseSession,
    ) -> dict[str, object]:
        """Grant the proposed list_apps entries, each measured again now.

        The owner approved exactly these arguments at the shared Tool Gate.
        Every entry must still name a current app whose identity, category,
        tier and launch arguments equal the proposal (else
        ``access_proposal_stale``) and that passes the same refusals as a
        listing (mandatory, unmeasured, elevated, deny tier). All or nothing:
        one stale or refused entry grants none. Open mode needs no grant.
        """
        config = session.call_policy
        if access_grants.access_mode_of(config) == "open":
            return result_envelope(
                action="request_access",
                status="active",
                ok=True,
                summary=(
                    "Open access mode: every app outside the protected categories is available "
                    "up to its tier; nothing needs to be granted."
                ),
                session=session,
                access=self._session_access(session),
            )
        host = self._host_platform
        scope = session_ref(session, self._host)
        measured = []
        for entry in request.apps:
            app = session.apps.get(entry.app_ref)
            try:
                if app is None:
                    raise self._stale_proposal(entry.app_ref, field="app_ref")
                await self._assert_portable_proposal_current(session, app)
                if app.pid > 0:
                    try:
                        host.assert_live_process_instance(app.pid, app.process_instance_id)
                    except ProcessIdentityError:
                        raise self._stale_proposal(entry.app_ref, field="app_ref") from None
                identity = await asyncio.to_thread(host.classify_app, app, thorough=True, cache=None)
                await self._assert_portable_proposal_current(session, app)
                fresh = replace(app, identity=identity)
                assert_windows_computer_use_app_allowed(
                    app_descriptor(session, self._host, fresh),
                    self._policy,
                    session=scope,
                    expected_ref=fresh.app_ref,
                    config=config,
                    required_tier="read",
                    require_grant=False,
                )
                if not identity.grant_keys:
                    raise ComputerUsePolicyError(
                        ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
                        "The app has no stable identity to grant; nothing was granted.",
                        details={"cause": "grant_identity_unavailable", "app_ref": entry.app_ref},
                    )
                public = access_grants.public_app_entry(fresh, session)
                mismatch = access_grants.entry_mismatch(entry, public)
                if mismatch is not None:
                    raise self._stale_proposal(entry.app_ref, field=mismatch)
            except ComputerUsePolicyError as refused:
                decision_audit.record_grants(
                    outcome="grant_refused",
                    config=config,
                    identities=[app.identity if app is not None else None],
                    reason=str((refused.error.details or {}).get("cause") or refused.error.code.value),
                )
                raise
            measured.append((fresh, public))
        granted = []
        for fresh, public in measured:
            session.apps[fresh.app_ref] = fresh
            key, grant = access_grants.grant_for(
                fresh, public, session, ai_instance_id=session.call_ai_instance_id,
            )
            session.grants[key] = grant
            granted.append(fresh.identity)
        decision_audit.record_grants(outcome="granted", config=config, identities=granted, count=len(granted))
        names = ", ".join(str(public["display_name"])[:80] for _fresh, public in measured)
        return result_envelope(
            action="request_access",
            status="granted",
            ok=True,
            summary=f"Granted {len(measured)} app(s) to this Computer Use session: {names}."[:1_900],
            session=session,
            access=self._session_access(session),
        )

    @staticmethod
    def _stale_proposal(app_ref: str, *, field: str) -> ComputerUsePolicyError:
        return ComputerUsePolicyError(
            ComputerUseErrorCode.ACCESS_PROPOSAL_STALE,
            "The proposed app no longer matches what is measured now; nothing was granted.",
            hint=("Call list_apps again and request access with its current entries. "
                  "For an uncatalogued portable executable, an ungranted launch(executable_path) "
                  "returns a fresh approval proposal without launching it; use that response's access fields."),
            details={"cause": "access_proposal_stale", "app_ref": app_ref, "field": field},
        )

    async def _publish_release_supervisor(
        self,
        session: ComputerUseSession,
        action: str,
    ) -> dict[str, object] | None:
        """Start the release supervisor and record it before any Down.

        The supervisor outlives a crashed owner on purpose (it keeps releasing
        held input), so crash recovery must see it exit before the host lease
        is released: its identity is in the ownership record before the first
        visible event. None: go on; otherwise the refusal (nothing was sent).
        """
        runtime = session.visible_input
        identify = getattr(runtime, "supervisor_identity", None)
        if not callable(identify):
            return None
        try:
            identity = await asyncio.to_thread(identify)
        except Exception as exc:
            logger.warning("Computer Use release supervisor could not start", exc_info=True)
            refused = {
                **backend_error(
                    action=action, session=session, outcome_unknown=False, cause="release_supervisor_unavailable",
                ),
                "dispatch_state": "not_dispatched",
            }
            from .input_release_supervisor import ReleaseSupervisorError
            if isinstance(exc, ReleaseSupervisorError) and exc.startup_cause:
                refused["error"]["details"]["supervisor_cause"] = exc.startup_cause
                if exc.startup_cause == "release_child_job_isolation_unavailable":
                    message = "Visible input was not sent because Windows kept the release watchdog in a process job."
                    refused["summary"] = refused["error"]["message"] = message
                    refused["error"]["hint"] = (
                        "The controller needs a release watchdog that can outlive it. "
                        "Starting another session under the same constrained process will not resolve this."
                    )
            return refused
        previous_activation_owner = session.native_activation_owner_identity
        if action == "activate_window" and previous_activation_owner is None:
            from kait_os_main.services.tools.shell_process_identity import capture_process_identity
            controller = await asyncio.to_thread(capture_process_identity, os.getpid())
            if (not isinstance(controller, dict) or controller.get("pid") != os.getpid()
                    or type(controller.get("create_time")) not in (int, float)
                    or controller["create_time"] <= 0):
                return {**backend_error(action=action, session=session, outcome_unknown=False,
                        cause="activation_owner_identity_unavailable"), "dispatch_state": "not_dispatched"}
            session.native_activation_owner_identity = controller
        if ((not identity or identity == session.supervisor_identity)
                and session.native_activation_owner_identity is previous_activation_owner):
            return None
        previous = session.supervisor_identity
        if identity:
            session.supervisor_identity = dict(identity)
        try:
            published = await owner_runtime.await_owner_step(
                self._publish_session_record(session, state="active", cleanup_complete=False),
                timeout=owner_runtime.stop_redis_step_seconds(),
                label="release supervisor record",
            )
        except TimeoutError:
            published = False
        if published:
            return None
        session.supervisor_identity = previous
        session.native_activation_owner_identity = previous_activation_owner
        return {
            **self._owner_blocked_result(action=action, lifecycle_state="unknown", cleanup_pending=False),
            "dispatch_state": "not_dispatched",
        }

    async def _status(self, *, user_id: str, kait_session_id: str) -> dict[str, Any]:
        session = self._sessions.get(user_id)
        if session is None or session.kait_session_id != kait_session_id:
            return result_envelope(
                action="status",
                status="inactive",
                ok=True,
                summary="No Windows Computer Use session is active.",
            )
        if session.active and not getattr(session.indicator, "is_active", False):
            self._mark_cancelled(session, "visible_control_unavailable")
            await self._force_close(session)
        if session.cancelled or not session.active:
            return result_envelope(
                action="status",
                status="cancelled",
                ok=True,
                summary="Windows Computer Use has been cancelled.",
                session=session,
            )
        refresh_error = await self._refresh_driver_session_if_due(
            session,
            action="status",
        )
        if refresh_error is not None:
            return refresh_error
        state = await session.adapter.call_tool(
            "get_session_state",
            {"session": session.driver_session_id},
        )
        if state.is_error:
            if state.structured_content.get("code") == "outcome_unknown":
                self._mark_cancelled(session, "runtime_timeout")
                await self._force_close(session)
            return backend_error(action="status", session=session, outcome_unknown=False)
        session.touch_driver_session()
        return result_envelope(
            action="status",
            status="active",
            ok=True,
            summary="Windows Computer Use is active.",
            session=session,
            driver=driver_summary(state),
            access=self._session_access(session),
        )

    async def _cancel(self, *, user_id: str, kait_session_id: str) -> dict[str, Any]:
        session = self._sessions.get(user_id)
        if session is None or session.kait_session_id != kait_session_id:
            return result_envelope(
                action="cancel",
                status="inactive",
                ok=True,
                summary="There is no Windows Computer Use session to cancel.",
            )
        self._mark_cancelled(session, "cancel_action")
        physical_complete = await self._force_close_physical(session)
        complete = await self._finish_force_close(session, physical_complete)
        return self._session_end_result(
            ComputerUseAction.CANCEL,
            session,
            physical_complete=physical_complete,
            complete=complete,
        )

    async def _end(self, *, user_id: str, kait_session_id: str) -> dict[str, Any]:
        session = self._sessions.get(user_id)
        if session is None or session.kait_session_id != kait_session_id:
            return result_envelope(
                action="end",
                status="ended",
                ok=True,
                summary="Windows Computer Use is already ended.",
            )
        physical_complete = await self._cleanup_physical(session, graceful=True)
        complete = await self._finish_cleanup(session, physical_complete, remove=True)
        return self._session_end_result(
            ComputerUseAction.END,
            session,
            physical_complete=physical_complete,
            complete=complete,
        )

    def _context_identity(
        self,
        context: dict[str, Any] | None,
    ) -> tuple[str, str]:
        resolved = context if isinstance(context, dict) else {}
        user_id = str(resolved.get("user_id") or "").strip()
        session_id = str(resolved.get("session_id") or "").strip()
        if not user_id or not session_id:
            raise ComputerUseContractError(
                ComputerUseErrorCode.SCOPE_MISMATCH,
                "Computer Use requires authenticated user_id and session_id context",
            )
        if (
            len(user_id) > 256
            or len(session_id) > 256
            or any(ord(char) < 32 for char in user_id + session_id)
        ):
            raise ComputerUseContractError(
                ComputerUseErrorCode.SCOPE_MISMATCH,
                "Computer Use user/session context is invalid",
            )
        return user_id, session_id

    def _require_session(
        self,
        user_id: str,
        kait_session_id: str,
    ) -> ComputerUseSession:
        session = self._sessions.get(user_id)
        if session is None or session.kait_session_id != kait_session_id or not session.active or session.cancelled:
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.SESSION_INACTIVE,
                "Start a Windows Computer Use session before this action.",
            )
        return session

    def _require_visible_control(self, session: ComputerUseSession) -> None:
        if not getattr(session.indicator, "is_active", False):
            self._mark_cancelled(session, "visible_control_unavailable")
            asyncio.create_task(self._force_close(session))
            raise ComputerUsePolicyError(
                ComputerUseErrorCode.STOPPED,
                "The visible Computer Use control is unavailable; the session was cancelled.",
            )

    def _mark_cancelled(self, session: ComputerUseSession, reason: str) -> None:
        if not session.cancelled:
            session.cancel(reason)
        event = self._cancel_events.get(session.public_session_id)
        if event is not None:
            event.set()

    async def _runtime_timeout(
        self, action: str, session: ComputerUseSession, *, runtime_result: Any | None = None,
    ) -> dict[str, Any]:
        self._mark_cancelled(session, "runtime_timeout")
        await self._force_close(session)
        result = backend_error(
            action=action, session=session, outcome_unknown=True, cause="runtime_timeout",
        )
        if runtime_result is not None:
            facts = runtime_result.structured_content
            # Preserve transport timing, not a guessed application-stage cause.
            for field in ("runtime_tool", "rpc_timeout_seconds", "rpc_elapsed_ms"):
                if field in facts:
                    result["error"]["details"][field] = facts[field]
        return result

    async def _force_close(self, session: ComputerUseSession) -> bool:
        cleanup_complete = await self._force_close_physical(session)
        return await self._finish_force_close(session, cleanup_complete)

    async def _force_close_physical(self, session: ComputerUseSession) -> bool:
        """The physical-Esc half of a force close; no Redis call.

        Keepalive and watchdog stop, held input is released, the driver
        session is revoked and the indicator goes off. Returns whether all of
        it is verified.
        """
        cleanup_complete = False
        try:
            await self._stop_driver_keepalive(session)
            await self._stop_session_watchdog(session)
            cleanup_complete = True
        except Exception:
            logger.warning("Cua keepalive stop failed during cancellation", exc_info=True)
        code_closed = await self._close_code_runtime(session)
        screen_closed = await self._close_screen_surface(session)
        input_closed = await self._close_visible_input(session)
        cleanup_complete = code_closed and screen_closed and input_closed and cleanup_complete
        try:
            await session.adapter.revoke_session(session.driver_session_id)
        except Exception:
            cleanup_complete = False
            logger.warning("Cua session revoke failed during cancellation", exc_info=True)
        indicator_closed = self._stop_indicator(session)
        return indicator_closed and cleanup_complete

    async def _finish_force_close(self, session: ComputerUseSession, cleanup_complete: bool) -> bool:
        """Publish a force close's record (bounded) and forget the session once both hold."""
        session.cleanup_complete = cleanup_complete
        try:
            published = await self._publish_session_record(
                session,
                state="ended" if cleanup_complete else "cleanup_pending",
                cleanup_complete=cleanup_complete,
                cleanup_error=None if cleanup_complete else "native_cleanup_incomplete",
            )
        except Exception:
            published = False
            logger.warning("Cua cleanup record publication failed", exc_info=True)
        if cleanup_complete and published:
            if self._sessions.get(session.user_id) is session:
                self._sessions.pop(session.user_id, None)
                self._cancel_events.pop(session.public_session_id, None)
            return True
        if cleanup_complete and not published:
            session.cleanup_complete = False
        return False

    @staticmethod
    async def _reclaim_observation_assets(session: ComputerUseSession) -> bool:
        """Reclaim this session's session_scoped observation images.

        Teardown must not fail because a cache delete failed; the reclaim itself
        logs what it could not remove.
        """
        from .observation_capture import reclaim_observation_assets

        try:
            return await reclaim_observation_assets(session)
        except Exception:
            logger.warning("Observation asset reclaim failed", exc_info=True)
            return False

    @staticmethod
    async def _close_code_runtime(session: ComputerUseSession) -> bool:
        runtime = getattr(session, "code_runtime", None)
        if runtime is None:
            return True
        try:
            closed = await runtime.close()
        except Exception:
            logger.warning("Desktop code kernel cleanup failed", exc_info=True)
            return False
        if closed:
            session.code_runtime = None
        return bool(closed)

    @staticmethod
    async def _close_visible_input(session: ComputerUseSession) -> bool:
        runtime = session.visible_input
        if runtime is None:
            return True
        try:
            # Guard owns thread-local DPI context: close on its entering loop thread.
            closed = runtime.close()
        except Exception:
            closed = False
        if closed:
            session.visible_input = None
        return closed

    async def _require_backend_success(
        self,
        session: ComputerUseSession,
        result: NormalizedRuntimeResult,
        label: str,
    ) -> None:
        if not result.is_error:
            return
        code = result.structured_content.get("code")
        if code == "outcome_unknown":
            self._mark_cancelled(session, "runtime_timeout")
            await self._force_close(session)
        # Carry the adapter's restored classification to the outermost handler.
        # A bare RuntimeError here discarded it, so a dead driver process was
        # reported as the generic runtime_failure and read like an app refusal.
        dispatch_state = result.structured_content.get("dispatch_state")
        if dispatch_state not in {"not_dispatched", "unknown"}:
            dispatch_state = "unknown"
        detail = result.structured_content.get("driver_detail")
        raise BackendFailure(
            label,
            cause=code if isinstance(code, str) and code else "runtime_failure",
            dispatch_state=dispatch_state,
            driver_detail=detail if isinstance(detail, str) else None,
            outcome_unknown=code == "outcome_unknown",
        )

    async def _cleanup(
        self,
        session: ComputerUseSession,
        *,
        graceful: bool,
        remove: bool,
    ) -> bool:
        cleanup_complete = await self._cleanup_physical(session, graceful=graceful)
        return await self._finish_cleanup(session, cleanup_complete, remove=remove)

    async def _cleanup_physical(self, session: ComputerUseSession, *, graceful: bool) -> bool:
        """The local half of a cleanup; no Redis call.

        The session goes inactive, keepalive and watchdog stop, a graceful one
        ends the driver session, held input is released, the adapter closes and
        the indicator goes off. Returns whether all of it is verified.
        """
        await self._stop_driver_keepalive(session)
        await self._stop_session_watchdog(session)
        session.active = False
        session.generation += 1
        event = self._cancel_events.get(session.public_session_id)
        if event is not None:
            event.set()
        if graceful:
            try:
                await session.adapter.call_tool(
                    "end_session",
                    {"session": session.driver_session_id},
                )
            except Exception:
                logger.debug("Cua graceful end failed; forcing close", exc_info=True)
        code_closed = await self._close_code_runtime(session)
        screen_closed = await self._close_screen_surface(session)
        cleanup_complete = await self._close_visible_input(session)
        cleanup_complete = code_closed and screen_closed and cleanup_complete
        # session_scoped observation images belong to this session; reclaim them
        # here or they accumulate forever (measured: 494MB across 68 sessions).
        await self._reclaim_observation_assets(session)
        try:
            await session.adapter.close()
        except Exception:
            cleanup_complete = False
            logger.warning("Cua adapter close failed", exc_info=True)
        indicator_closed = self._stop_indicator(session)
        return indicator_closed and cleanup_complete

    async def _finish_cleanup(
        self,
        session: ComputerUseSession,
        cleanup_complete: bool,
        *,
        remove: bool,
    ) -> bool:
        """Publish a cleanup's record (bounded) and forget the session once both hold."""
        session.cleanup_complete = cleanup_complete
        published = await self._publish_session_record(
            session,
            state="ended" if cleanup_complete else "cleanup_pending",
            cleanup_complete=cleanup_complete,
            cleanup_error=None if cleanup_complete else "native_cleanup_incomplete",
        )
        if cleanup_complete and not published:
            session.cleanup_complete = False
            cleanup_complete = False
        if (
            cleanup_complete
            and remove
            and self._sessions.get(session.user_id) is session
        ):
            self._sessions.pop(session.user_id, None)
            self._cancel_events.pop(session.public_session_id, None)
        return cleanup_complete

    @staticmethod
    def _stop_indicator(session: ComputerUseSession) -> bool:
        try:
            # False is the indicator's successful already-stopped no-op.
            session.indicator.stop()
        except Exception:
            logger.warning("Computer Use indicator stop failed", exc_info=True)
            return False
        return True

__all__ = ["DesktopComputerUseAuthority"]
