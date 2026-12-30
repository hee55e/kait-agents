"""Admin runtime control helpers."""

from __future__ import annotations

import asyncio
import logging
import os
import time

from kait_os_main.tools.handlers.common.handler_io import extract_trace_id
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.tool_result_presentation import prune_null_values

ADMIN_RUNTIME_FAILED = "ADMIN_RUNTIME_FAILED"

logger = logging.getLogger(__name__)


def runtime_process_identity() -> dict[str, object]:
    """Identify this process without claiming anything about refresh effects.

    Use this on paths that are not a runtime refresh (for example a
    ``process_restart`` denial) so they never inherit ``refresh_reloads``
    statements about registries that were not actually rebuilt.
    """
    return {
        "current_process": {"name": str(os.getenv("KAIT_PROCESS_NAME") or "<unset>"), "pid": os.getpid()},
        "refresh_scope": "current_process_only",
    }


def runtime_refresh_scope() -> dict[str, object]:
    """Describe exactly what a runtime refresh does and does not reload.

    Manifest-discovered registry modules (context filters, connectors, handlers,
    UTCP tools) ARE re-read from disk source and re-published in this process:
    ``RegistryBase._import_registry_module(fresh=True)`` compiles the current
    file, purges the package's stale ``__pycache__`` and swaps the class. Host
    core modules and the process itself are not reloaded.

    Keep this list literal and accurate: it is the only signal a caller has for
    deciding whether an edit can take effect without a restart. An over-broad
    "no Python code reload" claim previously caused a live filter to be judged
    absent when it had in fact been hot-reloaded.
    """
    return {
        **runtime_process_identity(),
        "refresh_reloads": [
            "Manifest-discovered registry modules are re-read from disk source (fresh=True)",
            "Filter, connector, handler and UTCP registries are rebuilt in this process",
        ],
        "refresh_limitations": [
            "No sibling backend/worker refresh",
            "No process restart",
            "No host core module reload (non-manifest kait_os_main modules keep their loaded code)",
        ],
    }


def _build_envelope(
    *,
    success: bool,
    started_at: float,
    data: dict[str, object],
    trace_id: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    warnings: list[str] | None = None,
) -> dict[str, object]:
    envelope: dict[str, object] = {
        "success": bool(success),
        "data": {**runtime_refresh_scope(), **data} if data.get("restart_mode") == "runtime_refresh" else data,
        "meta": {
            "duration_ms": max(0, int((time.perf_counter() - started_at) * 1000)),
            "truncated": False,
            "warnings": list(warnings or []),
        },
    }
    if not success:
        envelope["error_code"] = error_code or ADMIN_RUNTIME_FAILED
        envelope["error_message"] = error_message or "runtime control failed"
    if trace_id is not None:
        envelope["meta"]["trace_id"] = trace_id
    return prune_null_values(envelope)


def _reload_utcp_manuals() -> dict[str, object]:
    from kait_os_main.tools.tool_registry import clear_request_utcp_manuals, load_utcp_manuals_from_disk, utcp_manuals

    previous_count = len(utcp_manuals or {})
    load_utcp_manuals_from_disk()
    clear_request_utcp_manuals()
    current_count = len(utcp_manuals or {})
    return {
        "status": "ok",
        "previous_count": int(previous_count),
        "current_count": int(current_count),
    }


def _reload_connector_manifest() -> dict[str, object]:
    from kait_os_main.services.connector_handlers.registry import connector_registry

    previous_count = len(connector_registry.list_connector_ids())
    connector_registry.reload_manifest()
    current_count = len(connector_registry.list_connector_ids())
    epoch = int(connector_registry.increment_epoch())
    return {
        "status": "ok",
        "previous_count": int(previous_count),
        "current_count": int(current_count),
        "epoch": epoch,
    }


def get_messenger_ingress_state_snapshot() -> dict[str, object]:
    try:
        from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

        return get_messenger_handler().get_ingress_runtime_state()
    except Exception as exc:
        logger.warning("Failed to read messenger ingress state: %s", exc)
        return {
            "paused": False,
            "reason": None,
            "paused_at": None,
            "source": None,
            "error": str(exc),
        }


def get_account_messenger_ingress_state_snapshot(*, user_id: object) -> dict[str, object]:
    from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

    handler = get_messenger_handler()
    return handler.get_effective_ingress_runtime_state(user_id)


async def _set_messenger_ingress_state(
    *,
    paused: bool,
    reason: str | None = None,
    source: str | None = None,
) -> dict[str, object]:
    from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

    handler = get_messenger_handler()
    return await handler.set_ingress_paused(
        paused=paused,
        reason=reason,
        source=source,
    )


async def _stop_messenger_runtime_listeners() -> dict[str, object]:
    from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

    stopped_count = await get_messenger_handler().stop_runtime_listeners()
    return {
        "status": "ok",
        "stopped_count": int(stopped_count),
    }


async def _resume_messenger_runtime_listeners() -> dict[str, object]:
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler
    from kait_os_main.services.connector_handlers.messenger_handler_parts.flows.channel_runtime_channel_ops import (
        MessengerRuntimeResumeError,
    )

    async with AsyncSessionLocal() as db:
        try:
            resumed_count = await get_messenger_handler().resume_runtime_channels(db)
        except MessengerRuntimeResumeError as exc:
            return {
                "status": "failed",
                "resumed_count": int(exc.resumed),
                "failed_count": int(exc.failed),
                "error": str(exc),
            }

    return {
        "status": "ok",
        "resumed_count": int(resumed_count),
        "failed_count": 0,
    }


async def _set_account_messenger_ingress_state(
    *,
    user_id: object,
    paused: bool,
    reason: str | None = None,
    source: str | None = None,
) -> dict[str, object]:
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler

    handler = get_messenger_handler()
    async with AsyncSessionLocal() as db:
        return await handler.set_account_ingress_paused(
            db=db,
            user_id=user_id,
            paused=paused,
            reason=reason,
            source=source,
        )


async def _cancel_active_execution_states(
    *,
    reason: str,
    user_id: object | None = None,
) -> dict[str, object]:
    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.events.event_bus import get_event_bus
    from kait_os_main.services.execution.execution_backend import get_inprocess_task
    from uuid import UUID as UUIDType

    scanned_count = 0
    cancelled_ids: list[str] = []
    normalized_user_id: UUIDType | None = None
    if user_id is not None:
        try:
            normalized_user_id = UUIDType(str(user_id))
        except Exception as exc:
            raise ValueError("invalid user_id for execution cancel scope") from exc

    async with AsyncSessionLocal() as db:
        active_states = await crud_execution_state.get_active_executions(
            db,
            user_id=normalized_user_id,
        )
        scanned_count = len(active_states)
        for state in active_states:
            execution_id = getattr(state, "execution_id", None)
            user_id = getattr(state, "user_id", None)
            if execution_id is None or user_id is None:
                continue
            cancelled = await crud_execution_state.cancel_execution(
                db=db,
                execution_id=execution_id,
                user_id=user_id,
                reason=reason,
                reason_category="cancel",
                message=reason,
            )
            if cancelled:
                cancelled_ids.append(str(execution_id))
        if cancelled_ids:
            await db.commit()

    publish_failures = 0
    if cancelled_ids:
        try:
            bus = get_event_bus()
            async with bus:
                for execution_id in cancelled_ids:
                    try:
                        await bus.publish(
                            execution_id,
                            {"event": "cancel_requested", "data": {"reason": reason}},
                        )
                    except Exception as exc:
                        publish_failures += 1
                        logger.warning(
                            "Failed to publish cancel_requested for execution %s: %s",
                            execution_id,
                            exc,
                        )
        except Exception as exc:
            publish_failures = len(cancelled_ids)
            logger.warning("Failed to open event bus for cancel_requested publish: %s", exc)

    inprocess_signalled = 0
    for execution_id in cancelled_ids:
        task = get_inprocess_task(execution_id)
        if task and not task.done():
            task.cancel()
            inprocess_signalled += 1

    return {
        "status": "ok",
        "scanned_count": scanned_count,
        "cancelled_count": len(cancelled_ids),
        "cancelled_execution_ids": cancelled_ids,
        "event_publish_failures": publish_failures,
        "inprocess_signalled_count": inprocess_signalled,
    }


async def _cancel_inprocess_execution_tasks(
    *,
    timeout_seconds: float = 5.0,
) -> dict[str, object]:
    from kait_os_main.services.execution.execution_backend import cancel_all_inprocess_tasks

    timeout = float(timeout_seconds) if timeout_seconds else 5.0
    if timeout <= 0:
        timeout = 5.0
    cancelled_count = await cancel_all_inprocess_tasks(timeout=timeout)
    return {
        "status": "ok",
        "cancelled_count": int(cancelled_count),
        "timeout_seconds": timeout,
    }


_COMPUTER_USE_KILL_COUNTS = (
    "local_owners",
    "local_sessions_ended",
    "local_cleanup_incomplete",
    "local_starting",
    "remote_cancelled",
    "remote_unreachable",
    "stale_recovered",
    "stale_unrecovered",
    "remote_enumeration_unavailable",
    "start_fence_unpublished",
    "failure_count",
)
# Counts that mean "a session may still hold the host, or another process may
# reopen one inside the fence": any of them is partial.
_COMPUTER_USE_UNVERIFIED_COUNTS = (
    "local_cleanup_incomplete",
    "local_starting",
    "remote_unreachable",
    "stale_unrecovered",
    "remote_enumeration_unavailable",
    "start_fence_unpublished",
    "failure_count",
)
# The emergency stop waits at most this long for the computer-use step, so a
# busy or silent remote owner never delays execution cancellation. The step
# keeps running in the background; a final sweep runs after cancellation.
_COMPUTER_USE_KILL_STEP_TIMEOUT_SECONDS = 5.0


async def _terminate_computer_use_sessions(
    *,
    reason: str,
    user_id: object | None = None,
) -> dict[str, object]:
    """Owner kill for Computer Use through the owner registry (no model call)."""
    from kait_os_main.services.runtime import computer_use_owner_runtime

    if user_id is None:
        summary = await computer_use_owner_runtime.terminate_all_computer_use_sessions(reason=reason)
    else:
        summary = await computer_use_owner_runtime.terminate_all_computer_use_sessions(
            reason=reason,
            user_id=str(user_id),
        )
    counts = {key: int(summary.get(key, 0) or 0) for key in _COMPUTER_USE_KILL_COUNTS}
    unverified = sum(counts[key] for key in _COMPUTER_USE_UNVERIFIED_COUNTS)
    result: dict[str, object] = {"status": "ok" if unverified == 0 else "partial", **counts}
    fence = summary.get("start_fence_seconds")
    if isinstance(fence, int) and not isinstance(fence, bool) and fence > 0:
        result["start_fence_seconds"] = fence
    return result


# Kills that outlive the step waiting for them: a strong reference keeps each
# alive until it ends; one no caller consumes has its error logged.
_BACKGROUND_COMPUTER_USE_KILLS: set[asyncio.Future] = set()
_DETACHED_COMPUTER_USE_KILLS: set[asyncio.Future] = set()


def _log_background_computer_use_kill(task: asyncio.Future) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "[AdminRuntimeControl] background computer use termination failed",
            exc_info=(type(error), error, error.__traceback__),
        )


def _finish_background_computer_use_kill(task: asyncio.Future) -> None:
    _BACKGROUND_COMPUTER_USE_KILLS.discard(task)
    detached = task in _DETACHED_COMPUTER_USE_KILLS
    _DETACHED_COMPUTER_USE_KILLS.discard(task)
    if detached:
        _log_background_computer_use_kill(task)
    elif not task.cancelled():
        task.exception()  # retrieved; the waiting step reports it


async def _bounded_computer_use_kill(*, reason: str, user_id: object | None = None) -> dict[str, object]:
    """Run the computer-use owner kill, waiting at most the step bound.

    Past the bound the kill keeps running in the background and the step
    reports ``partial`` (``timed_out``), so later emergency steps are never
    delayed by an owner that does not answer. The kill keeps a strong
    reference and its error is logged even if this step itself is cancelled.
    """
    kwargs: dict[str, object] = {"reason": reason}
    if user_id is not None:
        kwargs["user_id"] = user_id
    task = asyncio.ensure_future(_terminate_computer_use_sessions(**kwargs))
    _BACKGROUND_COMPUTER_USE_KILLS.add(task)
    task.add_done_callback(_finish_background_computer_use_kill)
    consumed = False
    try:
        done, _pending = await asyncio.wait({task}, timeout=_COMPUTER_USE_KILL_STEP_TIMEOUT_SECONDS)
        if task in done:
            consumed = True
            return task.result()
    finally:
        if not consumed:
            if task.done():
                _log_background_computer_use_kill(task)
            else:
                _DETACHED_COMPUTER_USE_KILLS.add(task)
    return {
        "status": "partial",
        "timed_out": True,
        "timeout_seconds": _COMPUTER_USE_KILL_STEP_TIMEOUT_SECONDS,
    }


async def _refresh_runtime_plugins(*, sync_context_filters: bool) -> dict[str, object]:
    from kait_os_main.app import get_app
    from kait_os_main.core.plugins import refresh_runtime_plugins_for_app

    result = await refresh_runtime_plugins_for_app(
        app=get_app(),
        sync_context_filters=bool(sync_context_filters),
        log=logger,
    )
    return {
        "status": "ok",
        "discovered": int(result.discovered),
        "synced_filters": int(result.synced_filters),
        "seeded_filters": int(result.seeded_filters),
        "plugin_errors": int(getattr(result.report, "error_count", 0)),
    }


def _refresh_handler_registry() -> dict[str, object]:
    from kait_os_main.tools.handlers.registry import get_handler_registry

    result = get_handler_registry().refresh(include_plugins=True)
    return {
        "status": "ok",
        "previous_count": int(result.get("previous_count", 0)),
        "current_count": int(result.get("current_count", 0)),
        "discovered_plugins": int(result.get("discovered_plugins", 0)),
        "failed_manifest_count": int(result.get("failed_manifest_count", 0)),
        "version": int(result.get("version", 0)),
    }


def _refresh_filter_registry() -> dict[str, object]:
    from kait_os_main.core.context.filters.registry import get_filter_registry

    result = get_filter_registry().refresh(include_plugins=True)
    return {
        "status": "ok",
        "previous_count": int(result.get("previous_count", 0)),
        "current_count": int(result.get("current_count", 0)),
        "discovered_plugins": int(result.get("discovered_plugins", 0)),
        "failed_manifest_count": int(result.get("failed_manifest_count", 0)),
        "version": int(result.get("version", 0)),
    }


async def _clear_orchestrator_cache() -> dict[str, object]:
    from kait_os_main.services.execution.orchestrator_manager import OrchestratorManager

    before = OrchestratorManager.get_stats()
    await OrchestratorManager.clear_all()
    after = OrchestratorManager.get_stats()
    return {
        "status": "ok",
        "previous_cached_instances": int(before.get("cached_instances", 0)),
        "current_cached_instances": int(after.get("cached_instances", 0)),
    }


def _refresh_native_connector_policy() -> dict[str, object]:
    """Report the service-generation boundary, without replacing policy globals.

    User policy is still read per request. Changing its Python implementation is
    not a registry refresh and requires the managed process-restart owner.
    """
    return {
        "status": "skipped",
        "reason": "service_policy_code_requires_process_restart",
        "provider_replaced": False,
        "process_restart": False,
    }


async def restart_backend_runtime_refresh(
    params: dict[str, object] | None = None,
    context: dict[str, object] | None = None,
) -> dict[str, object]:
    """
    Process kill 없이 허용된 런타임 레지스트리/캐시만 재동기화한다.
    서비스 Python 코드 교체나 프로세스 재시작을 수행했다고 주장하지 않는다.
    """

    payload = params if isinstance(params, dict) else {}
    started_at = time.perf_counter()
    trace_id = extract_trace_id(payload, context)
    steps: list[dict[str, object]] = []
    warnings: list[str] = []
    failures: list[dict[str, str]] = []
    sync_context_filters = bool(payload.get("sync_context_filters", True))

    if coerce_bool_value(payload.get("dry_run"), default=False):
        return _build_envelope(
            success=True, started_at=started_at, trace_id=trace_id,
            data={
                "message": "런타임 새로고침 사전 확인입니다. 변경을 실행하지 않았습니다.",
                "restart_mode": "runtime_refresh", "dry_run": True,
                "process_restart": False, "pid": os.getpid(),
                "sync_context_filters": sync_context_filters,
                "steps": [{"step": name, "status": "planned"} for name in (
                    "native_connector_policy_refresh", "utcp_manual_reload",
                    "connector_manifest_reload", "runtime_plugin_refresh",
                    "handler_registry_refresh", "filter_registry_refresh", "orchestrator_cache_clear",
                )],
            },
        )

    def _record_failure(step: str, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        failures.append({"step": step, "error": message})
        steps.append({"step": step, "status": "failed", "error": message})
        logger.error("[AdminRuntimeControl] step failed: %s (%s)", step, message, exc_info=True)

    def _record_step(step: str, result: dict[str, object]) -> None:
        normalized = {"step": step, **dict(result or {})}
        steps.append(normalized)
        if str(normalized.get("status") or "").strip().lower() not in {"ok", "skipped"}:
            message = str(normalized.get("error") or normalized.get("reason") or "step reported failure")
            failures.append({"step": step, "error": message})

    try:
        _record_step("native_connector_policy_refresh", _refresh_native_connector_policy())
    except Exception as exc:
        _record_failure("native_connector_policy_refresh", exc)

    try:
        _record_step("utcp_manual_reload", _reload_utcp_manuals())
    except Exception as exc:
        _record_failure("utcp_manual_reload", exc)

    try:
        _record_step("connector_manifest_reload", _reload_connector_manifest())
    except Exception as exc:
        _record_failure("connector_manifest_reload", exc)

    try:
        _record_step(
            "runtime_plugin_refresh",
            await _refresh_runtime_plugins(sync_context_filters=sync_context_filters),
        )
    except Exception as exc:
        _record_failure("runtime_plugin_refresh", exc)

    try:
        _record_step("handler_registry_refresh", _refresh_handler_registry())
    except Exception as exc:
        _record_failure("handler_registry_refresh", exc)

    try:
        _record_step("filter_registry_refresh", _refresh_filter_registry())
    except Exception as exc:
        _record_failure("filter_registry_refresh", exc)

    try:
        _record_step("orchestrator_cache_clear", await _clear_orchestrator_cache())
    except Exception as exc:
        _record_failure("orchestrator_cache_clear", exc)

    if failures:
        warnings.append("runtime_refresh_partial_failure")
        return _build_envelope(
            success=False,
            started_at=started_at,
            trace_id=trace_id,
            warnings=warnings,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="백엔드 런타임 재시작에 실패했습니다.",
            data={
                "message": "재시작 실패",
                "restart_mode": "runtime_refresh",
                "process_restart": False,
                "pid": os.getpid(),
                "failures": failures,
                "steps": steps,
            },
        )

    return _build_envelope(
        success=True,
        started_at=started_at,
        trace_id=trace_id,
        warnings=warnings,
        data={
            "message": "런타임 레지스트리/캐시 새로고침이 완료되었습니다. 프로세스는 재시작하지 않았습니다.",
            "restart_mode": "runtime_refresh",
            "process_restart": False,
            "pid": os.getpid(),
            "steps": steps,
        },
    )


async def emergency_stop_all_runtime(
    params: dict[str, object] | None = None,
    context: dict[str, object] | None = None,
) -> dict[str, object]:
    payload = params if isinstance(params, dict) else {}
    started_at = time.perf_counter()
    trace_id = extract_trace_id(payload, context)
    warnings: list[str] = []
    failures: list[dict[str, str]] = []
    steps: list[dict[str, object]] = []

    should_pause_messenger_ingress = coerce_bool_value(payload.get("pause_messenger_ingress"), default=True)
    should_cancel_active_executions = coerce_bool_value(payload.get("cancel_active_executions"), default=True)
    should_cancel_inprocess_tasks = coerce_bool_value(payload.get("cancel_inprocess_tasks"), default=True)
    should_terminate_computer_use = coerce_bool_value(payload.get("terminate_computer_use"), default=True)
    reason = str(payload.get("reason") or "manual_emergency_stop").strip() or "manual_emergency_stop"
    source = str(payload.get("source") or "admin_runtime_control").strip() or "admin_runtime_control"
    timeout_seconds = payload.get("inprocess_cancel_timeout_seconds")
    try:
        timeout_value = float(timeout_seconds) if timeout_seconds is not None else 5.0
    except (TypeError, ValueError):
        timeout_value = 5.0

    def _record_failure(step: str, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        failures.append({"step": step, "error": message})
        steps.append({"step": step, "status": "failed", "error": message})
        logger.error("[AdminRuntimeControl] emergency stop step failed: %s (%s)", step, message, exc_info=True)

    async def _computer_use_step(step: str) -> None:
        # The only step with a physical effect (host mouse/keyboard). Goes
        # through the owner registry, never through a model/tool call, and is
        # bounded so it never delays the steps after it.
        try:
            computer_use_result = await _bounded_computer_use_kill(reason=reason)
            steps.append({"step": step, **computer_use_result})
            if computer_use_result.get("status") != "ok":
                failures.append(
                    {
                        "step": step,
                        "error": "computer use cleanup could not be verified for every session",
                    }
                )
        except Exception as exc:
            _record_failure(step, exc)

    if should_terminate_computer_use:
        await _computer_use_step("computer_use_terminate_all")

    if should_pause_messenger_ingress:
        try:
            steps.append(
                {
                    "step": "messenger_ingress_pause",
                    "status": "ok",
                    **(
                        await _set_messenger_ingress_state(
                            paused=True,
                            reason=reason,
                            source=source,
                        )
                    ),
                }
            )
        except Exception as exc:
            _record_failure("messenger_ingress_pause", exc)

        try:
            steps.append(
                {
                    "step": "messenger_runtime_listener_stop",
                    **(await _stop_messenger_runtime_listeners()),
                }
            )
        except Exception as exc:
            _record_failure("messenger_runtime_listener_stop", exc)

    if should_cancel_active_executions:
        try:
            execution_cancel_result = await _cancel_active_execution_states(reason=reason)
            steps.append({"step": "execution_cancel_all", **execution_cancel_result})
            publish_failures = int(execution_cancel_result.get("event_publish_failures", 0) or 0)
            if publish_failures > 0:
                failures.append(
                    {
                        "step": "execution_cancel_all",
                        "error": f"cancel signal delivery failed for {publish_failures} execution(s)",
                    }
                )
        except Exception as exc:
            _record_failure("execution_cancel_all", exc)

    if should_cancel_inprocess_tasks:
        try:
            steps.append(
                {
                    "step": "inprocess_task_cancel_all",
                    **(await _cancel_inprocess_execution_tasks(timeout_seconds=timeout_value)),
                }
            )
        except Exception as exc:
            _record_failure("inprocess_task_cancel_all", exc)

    if should_terminate_computer_use:
        # Final sweep: an agent that was still running before its execution
        # was cancelled could have opened a session in between (the restart
        # fence refuses new starts; this ends anything that slipped through).
        await _computer_use_step("computer_use_final_sweep")

    if not (
        should_pause_messenger_ingress
        or should_cancel_active_executions
        or should_cancel_inprocess_tasks
        or should_terminate_computer_use
    ):
        warnings.append("emergency_stop_noop")

    if failures:
        warnings.append("emergency_stop_partial_failure")
        return _build_envelope(
            success=False,
            started_at=started_at,
            trace_id=trace_id,
            warnings=warnings,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="긴급 중단 일부 단계가 실패했습니다.",
            data={
                "message": "긴급 중단 실패",
                "action": "emergency_stop_all",
                "pid": os.getpid(),
                "failures": failures,
                "steps": steps,
            },
        )

    return _build_envelope(
        success=True,
        started_at=started_at,
        trace_id=trace_id,
        warnings=warnings,
        data={
            "message": "긴급 중단이 완료되었습니다.",
            "action": "emergency_stop_all",
            "pid": os.getpid(),
            "steps": steps,
        },
    )


async def resume_messenger_ingress_runtime(
    params: dict[str, object] | None = None,
    context: dict[str, object] | None = None,
) -> dict[str, object]:
    payload = params if isinstance(params, dict) else {}
    started_at = time.perf_counter()
    trace_id = extract_trace_id(payload, context)
    source = str(payload.get("source") or "admin").strip() or "admin"
    steps: list[dict[str, object]] = []
    failures: list[dict[str, str]] = []

    try:
        state = await _set_messenger_ingress_state(
            paused=False,
            source=source,
        )
        steps.append({"step": "messenger_ingress_resume", "status": "ok", **state})
    except Exception as exc:
        logger.error("[AdminRuntimeControl] messenger ingress resume failed: %s", exc, exc_info=True)
        return _build_envelope(
            success=False,
            started_at=started_at,
            trace_id=trace_id,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="메신저 인바운드 재개에 실패했습니다.",
            data={
                "message": "메신저 인바운드 재개 실패",
                "action": "resume_messenger_ingress",
                "failures": [{"step": "messenger_ingress_resume", "error": str(exc)}],
                "steps": [{"step": "messenger_ingress_resume", "status": "failed", "error": str(exc)}],
            },
        )

    try:
        listener_result = await _resume_messenger_runtime_listeners()
        steps.append({"step": "messenger_runtime_listener_resume", **listener_result})
        if listener_result.get("status") != "ok":
            failures.append(
                {
                    "step": "messenger_runtime_listener_resume",
                    "error": str(listener_result.get("error") or "runtime listener recovery failed"),
                }
            )
    except Exception as exc:
        message = str(exc) or exc.__class__.__name__
        logger.error("[AdminRuntimeControl] messenger runtime listener resume failed: %s", message, exc_info=True)
        failures.append({"step": "messenger_runtime_listener_resume", "error": message})
        steps.append({"step": "messenger_runtime_listener_resume", "status": "failed", "error": message})

    if failures:
        return _build_envelope(
            success=False,
            started_at=started_at,
            trace_id=trace_id,
            warnings=["messenger_ingress_resume_partial_failure"],
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="메신저 인바운드는 열렸지만 런타임 리스너 일부를 복구하지 못했습니다.",
            data={
                "message": "메신저 인바운드 부분 재개",
                "action": "resume_messenger_ingress",
                "state": state,
                "failures": failures,
                "steps": steps,
            },
        )

    return _build_envelope(
        success=True,
        started_at=started_at,
        trace_id=trace_id,
        data={
            "message": "메신저 인바운드와 런타임 리스너를 재개했습니다.",
            "action": "resume_messenger_ingress",
            "state": state,
            "steps": steps,
        },
    )


async def emergency_stop_account_runtime(
    *,
    user_id: object,
    params: dict[str, object] | None = None,
    context: dict[str, object] | None = None,
) -> dict[str, object]:
    payload = params if isinstance(params, dict) else {}
    started_at = time.perf_counter()
    trace_id = extract_trace_id(payload, context)
    warnings: list[str] = []
    failures: list[dict[str, str]] = []
    steps: list[dict[str, object]] = []

    should_pause_messenger_ingress = coerce_bool_value(payload.get("pause_messenger_ingress"), default=True)
    should_cancel_active_executions = coerce_bool_value(payload.get("cancel_active_executions"), default=True)
    # Computer Use sessions are this account's running work: by default they
    # stop together with its executions, so an inbound-only stop
    # (cancel_active_executions=false) leaves them alone. Either can be asked
    # for explicitly.
    should_terminate_computer_use = coerce_bool_value(
        payload.get("terminate_computer_use"),
        default=should_cancel_active_executions,
    )
    reason = str(payload.get("reason") or "manual_account_emergency_stop").strip() or "manual_account_emergency_stop"
    source = str(payload.get("source") or "account_runtime_control").strip() or "account_runtime_control"

    def _record_failure(step: str, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        failures.append({"step": step, "error": message})
        steps.append({"step": step, "status": "failed", "error": message})
        logger.error("[AdminRuntimeControl] account emergency step failed: %s (%s)", step, message, exc_info=True)

    async def _computer_use_step(step: str) -> None:
        # Only this user's Computer Use sessions, through the owner registry,
        # bounded, and fenced against an immediate restart for this user.
        try:
            computer_use_result = await _bounded_computer_use_kill(reason=reason, user_id=str(user_id))
            steps.append({"step": step, **computer_use_result})
            if computer_use_result.get("status") != "ok":
                failures.append(
                    {
                        "step": step,
                        "error": "computer use cleanup could not be verified for every session",
                    }
                )
        except Exception as exc:
            _record_failure(step, exc)

    if should_terminate_computer_use:
        await _computer_use_step("computer_use_terminate_account")

    if should_pause_messenger_ingress:
        try:
            steps.append(
                {
                    "step": "messenger_ingress_pause_account",
                    "status": "ok",
                    **(
                        await _set_account_messenger_ingress_state(
                            user_id=user_id,
                            paused=True,
                            reason=reason,
                            source=source,
                        )
                    ),
                }
            )
        except Exception as exc:
            _record_failure("messenger_ingress_pause_account", exc)

    if should_cancel_active_executions:
        try:
            steps.append(
                {
                    "step": "execution_cancel_all_account",
                    **(await _cancel_active_execution_states(reason=reason, user_id=user_id)),
                }
            )
        except Exception as exc:
            _record_failure("execution_cancel_all_account", exc)

    if should_terminate_computer_use:
        await _computer_use_step("computer_use_final_sweep_account")

    if not (should_pause_messenger_ingress or should_cancel_active_executions or should_terminate_computer_use):
        warnings.append("account_emergency_stop_noop")

    if failures:
        warnings.append("account_emergency_stop_partial_failure")
        return _build_envelope(
            success=False,
            started_at=started_at,
            trace_id=trace_id,
            warnings=warnings,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="계정 긴급 중단 일부 단계가 실패했습니다.",
            data={
                "message": "계정 긴급 중단 실패",
                "action": "emergency_stop_account",
                "user_id": str(user_id),
                "failures": failures,
                "steps": steps,
            },
        )

    return _build_envelope(
        success=True,
        started_at=started_at,
        trace_id=trace_id,
        warnings=warnings,
        data={
            "message": "계정 긴급 중단이 완료되었습니다.",
            "action": "emergency_stop_account",
            "user_id": str(user_id),
            "steps": steps,
        },
    )


async def resume_account_messenger_ingress_runtime(
    *,
    user_id: object,
    params: dict[str, object] | None = None,
    context: dict[str, object] | None = None,
) -> dict[str, object]:
    payload = params if isinstance(params, dict) else {}
    started_at = time.perf_counter()
    trace_id = extract_trace_id(payload, context)
    source = str(payload.get("source") or "account_runtime_control").strip() or "account_runtime_control"

    try:
        state = await _set_account_messenger_ingress_state(
            user_id=user_id,
            paused=False,
            source=source,
        )
    except Exception as exc:
        logger.error("[AdminRuntimeControl] account messenger ingress resume failed: %s", exc, exc_info=True)
        return _build_envelope(
            success=False,
            started_at=started_at,
            trace_id=trace_id,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="계정 메신저 인바운드 재개에 실패했습니다.",
            data={
                "message": "계정 메신저 인바운드 재개 실패",
                "action": "resume_account_messenger_ingress",
                "user_id": str(user_id),
                "error": str(exc),
            },
        )

    return _build_envelope(
        success=True,
        started_at=started_at,
        trace_id=trace_id,
        data={
            "message": "계정 메신저 인바운드를 재개했습니다.",
            "action": "resume_account_messenger_ingress",
            "user_id": str(user_id),
            "state": state,
        },
    )


__all__ = [
    "restart_backend_runtime_refresh",
    "emergency_stop_all_runtime",
    "resume_messenger_ingress_runtime",
    "emergency_stop_account_runtime",
    "resume_account_messenger_ingress_runtime",
    "get_messenger_ingress_state_snapshot",
    "get_account_messenger_ingress_state_snapshot",
]
