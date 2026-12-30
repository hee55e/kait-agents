from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import kait_os_main.contracts.browser.timeouts as browser_timeouts
from kait_os_main.services.browser.runtime_adapters.chromium_attached import CHROMIUM_ATTACHED_UNSUPPORTED_ACTION_KINDS
from kait_os_main.services.browser.command_lane import (
    attach_browser_command_background_task,
    bind_current_browser_command_runtime,
)
from kait_os_main.services.browser.background_operations import (
    BrowserBackgroundOperationCapacityError,
    BrowserBackgroundOperationRegistry,
    BrowserBackgroundOperationScope,
)
from kait_os_main.services.browser.runtime_fingerprint import browser_runtime_fingerprint
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
    TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
    TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
    build_tool_background_task_ack,
)
from kait_os_main.services.execution.tool_background_task_continuation_scheduler import (
    emit_tool_background_task_terminal_notification,
)
from kait_os_main.contracts.browser import (
    BROWSER_DEFAULT_DISCOVER_LIMIT,
    BROWSER_DEFAULT_EXTRACT_LIMIT,
    BROWSER_DEFAULT_GRID_LIMIT,
    BROWSER_DEFAULT_TEXT_MAX_CHARS,
    CANONICAL_VISIBLE_BROWSER_SLOT_TYPE,
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionTarget,
    BrowserExtractKind,
    BrowserFormField,
    BrowserPolicyContract,
    BrowserRefsMode,
    BrowserSnapshotOptions,
    normalize_browser_runtime_mode,
    resolve_browser_download_timeout_ms,
    resolve_browser_result_limit,
    resolve_browser_result_limit_from_sources,
    resolve_browser_text_max_chars,
    resolve_browser_text_max_chars_from_params,
    resolve_browser_text_max_chars_from_sources,
)

from kait_os_main.contracts.browser.compatibility import (
    BROWSER_USE_EPHEMERAL_REUSE_SIGNATURE_FIELD,
    USER_CHROME_BROWSER_CONFIG_FIELD,
    build_browser_use_ephemeral_reuse_signature,
)
from kait_os_main.contracts.browser.public_action_policy import (
    BROWSER_SEQUENCE_STEP_KIND_ALIASES,
    resolve_browser_sequence_step_kind,
)
from kait_os_main.services.browser.interaction import BrowserTargetResolutionError

from .context import BrowserToolScope, build_browser_tool_policy
from . import action_request as browser_action_request
from . import element_screenshot as browser_element_screenshot
from . import result_projection as browser_result_projection
from .element_screenshot import (
    browser_element_screenshot_requested,
    element_screenshot_moved_response,
    element_screenshot_unresolved_response,
)
from . import target_resolution as browser_target_resolution
from .asset_actions import dispatch_browser_asset_action
from .response_compaction import (
    _normalize_id,
    _prune_browser_session_payload,
)
from .response_compaction import (
    _compact_extract_result,
    finalize_browser_tool_response as finalize_browser_tool_response,
)

if TYPE_CHECKING:
    from kait_os_main.services.browser.authority import BrowserAuthorityService


_NOT_CONNECTED_ERROR_CODE = "viewport_not_connected"
_VISIBLE_NOT_CONNECTED_REASON = "visible_browser_not_attached"
_VISIBLE_NOT_CONNECTED_NEXT_ACTION = "open_or_focus_visible_browser_viewport"
_VISIBLE_NOT_CONNECTED_HINT = (
    "Open or focus the visible Studio/Desktop browser viewport for this session, then retry once it connects."
)
_VISIBLE_PENDING_CONNECTION_NEXT_ACTION = "focus_visible_viewport_then_retry_once"
_VISIBLE_PENDING_CONNECTION_MESSAGE = (
    "Visible browser bridge is still disconnected after a bounded connection wait; "
    "this tool call is no longer waiting. Do not poll pending_connection indefinitely. "
    "Focus or mount the Studio browser viewport and retry once, or stop/reuse this pending session "
    "or use browser.open(runtime='isolated')."
)
_VISIBLE_PENDING_CONNECTION_HINT = (
    "This is a bounded readiness result, not an active wait. Open or focus the visible Studio/Desktop "
    "browser viewport for this session, retry once after it connects, then stop/reuse the pending "
    "session or use browser.open(runtime='isolated') if it remains pending."
)
_VISIBLE_PENDING_CONNECTION_RETRY_AFTER = "visible_browser_bridge_connected"
_VISIBLE_PENDING_CONNECTION_FALLBACK_ACTION = "browser.open(runtime='isolated')"
_AUTO_CREATED_VISIBLE_NOT_CONNECTED_ROOT_CAUSE = (
    "A fresh visible browser runtime was created for this start request, but no mounted Studio/Desktop browser "
    "viewport connected before startup completed."
)
_DETACHED_NOT_CONNECTED_REASON = "browser_runtime_not_connected"
_DETACHED_NOT_CONNECTED_NEXT_ACTION = "check_browser_runtime"
_SAFE_RETRY_NOT_CONNECTED = False
_START_NEGOTIATION_ERROR_CODE = "browser_start_negotiation_failed"
_VISIBLE_ATTACHMENT_ERROR_CODE = "browser_visible_attachment_required"
_BROWSER_USE_RUNTIME_MODES = {
    "existing_session",
    "managed_persistent",
    "ephemeral",
    "remote_cdp",
    "user_chrome",
}
_BROWSER_RUNTIME_CAPABILITY_HINTS = {
    "chromium_attached": {
        "unsupported_action_kinds": list(CHROMIUM_ATTACHED_UNSUPPORTED_ACTION_KINDS),
        "hint": "Visible Chromium-attached sessions use the shared viewport path. Consult unsupported_action_kinds for the loaded adapter; never switch account/runtime silently. Resize uses the backend viewport_profile contract.",
        "advanced_retry": {
            "action": "open",
            "runtime": "isolated",
            "then": "retry the original action with the returned session_id",
        },
    },
    "managed_persistent": {
        "requires": ["profile_or_isolated_profile"],
        "hint": "Managed persistent Browser-Use sessions need a named store: pass isolated_profile for a KAIT-owned profile directory that never touches the owner's real Chrome, or profile to reuse one of the owner's existing Chrome profile directories. Never switch account or runtime silently.",
    },
    "user_chrome": {
        "public_runtime": "user_chrome",
        "hint": "The owner's own Chrome or Edge (browser='chrome'|'edge'; omitted = the owner's default paired browser) through the KAIT Browser Connector, approved once by the owner: KAIT works in its own tab group in a KAIT window and sees only that group's tabs plus tabs the owner puts into it, cookies cannot be read, and the owner can stop KAIT in the browser at any time.",
    },
    "ephemeral": {
        "advanced": True,
        "public_runtime": "isolated",
        "hint": "Ephemeral Browser-Use sessions are isolated and detached from the user's visible viewport; create them explicitly with browser.open(runtime='isolated') when advanced controls are required.",
    },
}

logger = logging.getLogger(__name__)


_BROWSER_LONG_DOWNLOAD_TIMEOUT_MS = 120_000
_BROWSER_LONG_EXTRACT_MAX_CHARS = 500_000
_BROWSER_TASK_WAKE_CONTEXT_KEYS = (
    "execution_id",
    "current_execution_id",
    "tool_call_id",
    "tool_name",
    "processor_id",
    "session_id",
    "ai_instance_id",
    "user_id",
)
_BROWSER_ASYNC_OPERATIONS = BrowserBackgroundOperationRegistry()
_BROWSER_ASYNC_TASKS: set[asyncio.Task[None]] = set()


def _copy_browser_task_wake_context_values(wake_context: dict[str, Any], source: dict[str, Any] | None) -> None:
    if not isinstance(source, dict):
        return
    for key in _BROWSER_TASK_WAKE_CONTEXT_KEYS:
        value = source.get(key)
        if value not in (None, ""):
            wake_context[key] = value


def _build_browser_task_wake_context(context: dict[str, Any] | None) -> dict[str, Any]:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    wake_context: dict[str, Any] = {}
    _copy_browser_task_wake_context_values(wake_context, context)
    runtime_tool_context = get_tool_execution_context() or {}
    _copy_browser_task_wake_context_values(wake_context, runtime_tool_context)
    return wake_context


def _browser_background_operation_scope(scope: BrowserToolScope) -> BrowserBackgroundOperationScope:
    return BrowserBackgroundOperationScope.build(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
    )


async def _cleanup_auto_created_browser_session(
    *,
    service: BrowserAuthorityService,
    viewport_id: str | None,
    scope: BrowserToolScope,
    reason: str,
) -> bool:
    """Best-effort cleanup for a runtime provisioned by the current start/open call."""

    if not viewport_id:
        return False
    try:
        closed = bool(
            await service.stop_session(
                viewport_id,
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
            )
        )
    except Exception:
        logger.warning(
            "Browser auto-created session cleanup failed(viewport=%s reason=%s)",
            viewport_id,
            reason,
            exc_info=True,
        )
        return False
    if not closed:
        logger.warning(
            "Browser auto-created session cleanup was not acknowledged(viewport=%s reason=%s)",
            viewport_id,
            reason,
        )
    return closed


def _summarize_browser_background_result(result: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {"available": True, "ok": result.get("ok")}
    for key in ("action", "kind", "session_id", "browser_session_id", "suggested_filename"):
        value = result.get(key)
        if value not in (None, ""):
            summary[key] = value
    if result.get("ok") is False or result.get("success") is False:
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        if error:
            summary["error"] = {
                key: error.get(key)
                for key in ("code", "message", "details")
                if error.get(key) not in (None, "", {}, [])
            }
        elif result.get("error") not in (None, ""):
            summary["error"] = {"message": str(result.get("error"))}
        return summary
    asset = result.get("asset") if isinstance(result.get("asset"), dict) else None
    if asset:
        summary["asset"] = {
            key: asset.get(key)
            for key in ("method", "asset_kind", "mime_type", "filename", "local_path", "url", "suggested_filename")
            if asset.get(key) not in (None, "")
        }
    text = result.get("content_text")
    if isinstance(text, str):
        summary["content_text_chars"] = len(text)
        summary["content_text_preview"] = text[:1200]
    nested_result = result.get("result") if isinstance(result.get("result"), dict) else None
    if nested_result:
        items = nested_result.get("items")
        if isinstance(items, list):
            summary["item_count"] = len(items)
        # ``truncated`` answers "was anything you would have received dropped?";
        # ``content_truncated`` answers the narrower "was the body text itself cut?".
        # An items-only cut raises the first and not the second, so the summary
        # carries both - plus the character counts that say how much was lost.
        for key in (
            "kind",
            "count",
            "items_count",
            "truncated",
            "content_truncated",
            "full_text_chars",
            "returned_text_chars",
            "omitted_text_chars",
        ):
            value = nested_result.get(key)
            if value not in (None, ""):
                summary.setdefault("extract", {})[key] = value
    return summary


def _build_browser_terminal_snapshot(operation: dict[str, Any]) -> dict[str, Any]:
    operation_id = str(operation.get("operation_id") or "")
    result = operation.get("result") if isinstance(operation.get("result"), dict) else {}
    return {
        "session_id": operation.get("session_id"),
        "browser_action_id": operation_id,
        "tool_task_id": operation_id,
        "tool_name": "browser",
        "status": str(operation.get("status") or "unknown"),
        "action": operation.get("action"),
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "result_summary": _summarize_browser_background_result(result),
    }


def _build_browser_background_start_ack(*, action: str, operation_id: str, session_id: str) -> dict[str, Any]:
    ack = build_tool_background_task_ack(
        tool_task_id=operation_id,
        tool_name="browser",
        handle_field="browser_action_id",
        handle_id=operation_id,
        message=(
            f"Browser {action} action is running in background; terminal compact result will auto-wake when available."
        ),
    )
    ack.update({
        "action": action,
        "session_id": session_id,
        "browser_action_id": operation_id,
        "background_reason": "long_browser_action_detached",
        "terminal_result_retention": _BROWSER_ASYNC_OPERATIONS.retention_metadata(),
        "manual_inspection": {
            "action": "get_state",
            "browser_action_id": operation_id,
            "session_id": session_id,
            "role": "manual_inspection_recovery_detail",
        },
    })
    return ack


def _normalize_browser_operation_id(value: Any) -> str:
    return str(value or "").strip()


def _build_browser_operation_status_response(
    browser_action_id: Any,
    *,
    scope: BrowserToolScope,
) -> dict[str, Any]:
    operation_id = _normalize_browser_operation_id(browser_action_id)
    if not operation_id:
        return {
            "ok": False,
            "action": "get_state",
            "background_action_status": "not_found",
            "error": {
                "code": "missing_browser_action_id",
                "message": "browser_action_id is required for background operation recovery.",
            },
        }

    operation_scope = _browser_background_operation_scope(scope)
    lookup = _BROWSER_ASYNC_OPERATIONS.lookup(operation_id, scope=operation_scope)
    operation = lookup.operation
    if operation is None:
        return {
            "ok": False,
            "action": "get_state",
            "browser_action_id": operation_id,
            "background_action_status": "not_found",
            "error": {
                "code": "browser_action_not_found",
                "message": f"Browser background operation not found: {operation_id}",
            },
            "recovery": {
                "action": "get_state",
                "browser_action_id": operation_id,
                "reason": "background_operation_unavailable_for_current_scope",
                "detail_store": "backend_process_memory",
                "restart_survives": False,
            },
        }

    status = str(operation.get("status") or "unknown")
    result = operation.get("result") if isinstance(operation.get("result"), dict) else None
    response: dict[str, Any] = {
        "ok": True,
        "action": "get_state",
        "browser_action_id": operation_id,
        "session_id": operation.get("session_id"),
        "tool_name": "browser",
        "background_action_status": status,
        "source_action": operation.get("action"),
        "result_pending": status == "running",
        "terminal_result_available": isinstance(result, dict) and status in {"completed", "failed", "cancelled", "canceled"},
        "result_summary": _summarize_browser_background_result(result) if isinstance(result, dict) else {"available": False},
        "terminal_result_retention": _BROWSER_ASYNC_OPERATIONS.retention_metadata(operation),
    }
    if isinstance(result, dict):
        response["terminal_result"] = result
    if status in {"completed", "failed", "cancelled", "canceled"}:
        _BROWSER_ASYNC_OPERATIONS.consume_terminal(operation_id, scope=operation_scope)
    return response


def _start_browser_background_operation(
    *,
    action: str,
    session_id: str,
    scope: BrowserToolScope,
    context: dict[str, Any] | None,
    run_coro_factory: Any,
) -> dict[str, Any]:
    operation_id = f"browser_{uuid4().hex}"
    wake_context = _build_browser_task_wake_context(context)
    operation: dict[str, Any] = {
        "operation_id": operation_id,
        "tool_task_id": operation_id,
        "tool_name": "browser",
        "session_id": session_id,
        "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
        "terminal_journal_event": TOOL_BACKGROUND_TASK_CANONICAL_EVENT_TYPE,
        "terminal_result_delivery": TOOL_BACKGROUND_TASK_TERMINAL_DELIVERY,
        "status": "running",
        "action": action,
        "created_at": time.time(),
    }
    try:
        _BROWSER_ASYNC_OPERATIONS.register(
            operation,
            scope=_browser_background_operation_scope(scope),
        )
    except BrowserBackgroundOperationCapacityError as exc:
        return {
            "ok": False,
            "success": False,
            "action": action,
            "session_id": session_id,
            "error_code": "browser_background_capacity_reached",
            "error": {
                "code": "browser_background_capacity_reached",
                "message": str(exc),
            },
            "recovery": {
                "safe_retry": True,
                "hint": "Wait for a running browser background action to finish, then retry once.",
            },
        }

    async def _runner() -> None:
        cancelled_error: asyncio.CancelledError | None = None
        try:
            raw_result = await run_coro_factory()
            result = dict(raw_result) if isinstance(raw_result, dict) else {"ok": True, "action": action, "result": raw_result}
        except asyncio.CancelledError as exc:  # pragma: no cover - application shutdown boundary
            cancelled_error = exc
            result = {
                "ok": False,
                "success": False,
                "action": action,
                "error": {
                    "code": "browser_background_action_cancelled",
                    "message": "Browser background action was cancelled before completion.",
                },
            }
        except Exception as exc:  # pragma: no cover - defensive background boundary
            result = {
                "ok": False,
                "success": False,
                "action": action,
                "error": {
                    "code": "browser_background_action_failed",
                    "message": str(exc) or exc.__class__.__name__,
                    "details": {"exception_type": exc.__class__.__name__},
                },
            }
        terminal_status = (
            "cancelled"
            if cancelled_error is not None
            else "completed"
            if result.get("ok") is not False and result.get("success") is not False
            else "failed"
        )
        terminal_operation = _BROWSER_ASYNC_OPERATIONS.mark_terminal(
            operation_id,
            status=terminal_status,
            result=result,
            completed_at=time.time(),
        )
        try:
            notification = await emit_tool_background_task_terminal_notification(
                task_snapshot=_build_browser_terminal_snapshot(terminal_operation),
                tool_context=wake_context,
            )
        except Exception as exc:  # pragma: no cover - terminal wake is best-effort at tool boundary
            logger.warning(
                "Browser background terminal notification failed for %s: %s",
                operation_id,
                str(exc) or exc.__class__.__name__,
            )
        else:
            if isinstance(notification, dict) and notification.get("scheduled") is False:
                logger.debug("Browser background terminal notification not scheduled: %s", notification)
        if cancelled_error is not None:
            raise cancelled_error

    task = asyncio.create_task(_runner())
    _BROWSER_ASYNC_TASKS.add(task)
    task.add_done_callback(_BROWSER_ASYNC_TASKS.discard)
    # The public contract acks immediately, but this task is still driving the
    # runtime. Hold the command lane until it is terminal so the next command on the
    # same runtime cannot run beside it. The task object never leaves this process.
    attach_browser_command_background_task(task)
    return {"ok": True, "operation_id": operation_id, "task": task}

def _browser_download_ref_recovery(ref: str | None, *, reason: str = "ref_unresolved") -> dict[str, Any]:
    recovery: dict[str, Any] = {
        "safe_retry": True,
        "next_action": "browser.snapshot_then_download",
        "retry_sequence": ["browser.snapshot", "browser.download"],
        "refresh_ref_before_retry": True,
        "reason": reason,
        "hint": (
            "Run browser.snapshot for this session and retry browser.download with the newly returned ref. "
            "Snapshot refs and viewport coordinates can go stale after scroll, navigation, or DOM changes; "
            "if using explicit x/y from DOM/evaluate/getBoundingClientRect, pass coordinate_space='dom_client'."
        ),
    }
    normalized_ref = _normalize_id(ref)
    if normalized_ref is not None:
        recovery["stale_or_missing_ref"] = normalized_ref
    return recovery


BrowserExplicitTargetMismatch = browser_target_resolution.BrowserExplicitTargetMismatch


async def create_viewport(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from kait_os_main.tools.handlers.viewport.manager import create_viewport as create_viewport_impl

    return await create_viewport_impl(*args, **kwargs)


def _require_viewport_id(viewport_id: str | None) -> str:
    if viewport_id:
        return viewport_id
    raise ValueError("viewport_id is required for this browser action")


def _reserve_implicit_browser_use_session_id() -> str:
    """Mint the exact runtime id an implicit Browser-Use open is about to create.

    Must match ``ViewportSessionManager``'s own implicit id generation for
    ``browser_use`` (``str(uuid4())``) so the reserved id is the id the owner
    actually registers.
    """

    return str(uuid4())


def _resolve_created_viewport_id(created: dict[str, Any] | None) -> str | None:
    if not isinstance(created, dict):
        return None
    config_payload = created.get("config")
    config_viewport_id = config_payload.get("viewport_id") if isinstance(config_payload, dict) else None
    return (
        _normalize_id(created.get("viewport_id"))
        or _normalize_id(config_viewport_id)
        or _normalize_id(created.get("session_id"))
    )


def _created_viewport_is_owned_by_call(created: dict[str, Any] | None) -> bool:
    """Return whether this call received an owner-issued newly-created receipt."""

    if not isinstance(created, dict):
        return False
    return _normalize_id(created.get("creation_disposition")) == "created"


def _extract_created_viewport_error(created: dict[str, Any] | None) -> tuple[str, str, dict[str, Any]]:
    if not isinstance(created, dict):
        return "browser_runtime_creation_failed", "Failed to create browser runtime", {}
    error_payload = created.get("error")
    details: dict[str, Any] = {}
    if isinstance(error_payload, dict):
        raw_code = error_payload.get("code") or error_payload.get("error_code")
        raw_message = error_payload.get("message") or error_payload.get("error") or error_payload.get("detail")
        nested_details = error_payload.get("details")
        if isinstance(nested_details, dict):
            details.update(nested_details)
        else:
            for key in ("status_code", "response", "response_text"):
                if key in error_payload:
                    details[key] = error_payload[key]
    else:
        raw_code = None
        raw_message = error_payload
    raw_code = raw_code or created.get("error_code") or created.get("code")
    raw_message = raw_message or created.get("message") or created.get("error_message") or "Failed to create browser runtime"
    message = str(raw_message).strip() or "Failed to create browser runtime"
    normalized_message = message.lower()
    code = str(raw_code).strip() if raw_code else "browser_runtime_creation_failed"
    if "browser_use package is not installed" in normalized_message:
        code = "browser_runtime_unavailable"
    if not details:
        for key in ("status_code", "response", "response_text"):
            if key in created:
                details[key] = created[key]
    return code, message, details


def _build_browser_runtime_creation_failure(*, action: str, created: dict[str, Any] | None) -> dict[str, Any]:
    code, message, details = _extract_created_viewport_error(created)
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    response: dict[str, Any] = {
        "ok": False,
        "action": action,
        "error": error,
        "error_code": code,
    }
    recovery = created.get("recovery") if isinstance(created, dict) else None
    response_detail = (details.get("response") or {}).get("detail") if isinstance(details.get("response"), dict) else None
    if not isinstance(recovery, dict):
        recovery = response_detail.get("recovery") if isinstance(response_detail, dict) else None
    if isinstance(recovery, dict) and recovery:
        response["recovery"] = dict(recovery)
    # Whether the failed open already did something in the owner's browser (a user_chrome KAIT
    # window, for example). Reported only when the runtime said so; never guessed.
    side_effect = created.get("side_effect_started") if isinstance(created, dict) else None
    if not isinstance(side_effect, bool) and isinstance(response_detail, dict):
        side_effect = response_detail.get("side_effect_started")
    if isinstance(side_effect, bool):
        response["side_effect_started"] = side_effect
    if isinstance(created, dict):
        result = {
            key: value
            for key, value in created.items()
            if key not in {"success", "error", "error_code", "recovery", "side_effect_started"}
        }
        if result:
            response["result"] = result
    return response


def _context_with_browser_scope(context: dict[str, Any] | None, scope: BrowserToolScope) -> dict[str, Any]:
    scoped_context = dict(context or {})
    if scope.user_id is not None:
        scoped_context["user_id"] = scope.user_id
    if scope.owner_profile_id is not None:
        scoped_context["owner_profile_id"] = scope.owner_profile_id
        scoped_context.setdefault("owner_id", scope.owner_profile_id)
    if scope.bound_ai_id is not None:
        scoped_context["bound_ai_id"] = scope.bound_ai_id
    if scope.semantic_owner_id is not None:
        scoped_context["semantic_owner_id"] = scope.semantic_owner_id
    if scope.operator_ai_id is not None:
        scoped_context["operator_ai_id"] = scope.operator_ai_id
    if scope.browser_workspace_id is not None:
        scoped_context["browser_workspace_id"] = scope.browser_workspace_id
    return scoped_context


def _runtime_scope_for_resolved_target(
    caller_scope: BrowserToolScope,
    target: Any,
) -> BrowserToolScope:
    return browser_target_resolution.runtime_scope_for_resolved_target(
        caller_scope,
        target,
    )


def _resolve_existing_browser_session_identifier(
    *,
    browser_session_id: str | None,
    surface_session_id: str | None,
) -> str | None:
    return browser_target_resolution.resolve_existing_browser_session_identifier(
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
    )


def _build_browser_use_config(
    *,
    headed: bool,
    profile: str | None,
    isolated_profile: str | None = None,
    cdp_url: str | None,
    use_cloud: bool,
    cloud_timeout: int | None,
    cloud_proxy_country_code: str | None,
    cloud_profile_id: str | None,
    stealth: dict[str, Any] | None,
    recording: dict[str, Any] | None,
    user_chrome: bool = False,
    user_chrome_browser: str | None = None,
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "headed": bool(headed),
        "use_cloud": bool(use_cloud),
    }
    if user_chrome:
        config["user_chrome"] = True
        if user_chrome_browser:
            # Part of the reuse signature: a request for Edge never reuses a live Chrome session.
            config[USER_CHROME_BROWSER_CONFIG_FIELD] = user_chrome_browser
    if profile:
        config["profile"] = profile
    if isolated_profile:
        from kait_os_main.services.browser.isolated_profile import ISOLATED_PROFILE_CONFIG_FIELD

        config[ISOLATED_PROFILE_CONFIG_FIELD] = isolated_profile
    if cdp_url:
        config["cdp_url"] = cdp_url
    if cloud_timeout is not None:
        config["cloud_timeout"] = cloud_timeout
    if cloud_proxy_country_code:
        config["cloud_proxy_country_code"] = cloud_proxy_country_code
    if cloud_profile_id:
        config["cloud_profile_id"] = cloud_profile_id
    if stealth:
        config["stealth"] = dict(stealth)
    if recording:
        config["recording"] = dict(recording)
    return config


def _default_start_connection_timeout_ms(slot_type: str | None) -> int:
    return browser_timeouts.resolve_browser_connection_timeout_ms(slot_type)


def _start_connection_timeout_ms(slot_type: str | None, timeout_ms: int | None = None) -> int:
    return browser_timeouts.resolve_browser_connection_timeout_ms(slot_type, timeout_ms)


def _browser_session_is_connected(browser_session: Any) -> bool | None:
    connected = getattr(browser_session, "is_connected", None)
    if isinstance(connected, bool):
        return connected
    to_dict = getattr(browser_session, "to_dict", None)
    if callable(to_dict):
        payload = to_dict()
        if isinstance(payload, dict) and isinstance(payload.get("is_connected"), bool):
            return payload.get("is_connected")
    return None


async def _resolve_started_session(
    *,
    service: BrowserAuthorityService,
    viewport_id: str,
    slot_type: str | None,
    scope: BrowserToolScope,
    timeout_ms: int | None = None,
) -> tuple[Any, Any]:
    resolved_timeout_ms = _start_connection_timeout_ms(slot_type, timeout_ms)
    try:
        browser_session, surface_session = await service.resolve_existing_session(
            viewport_id,
            user_id=scope.user_id,
            owner_profile_id=scope.owner_profile_id,
            bound_ai_id=scope.bound_ai_id,
        )
    except LookupError:
        if slot_type == "browser_use":
            # BrowserAuthorityService.wait_for_connection() has a visible-browser fallback
            # on LookupError. That is correct for chromium_attached but poisonous for
            # detached Browser-Use start/open: runtime_mode='ephemeral' must not silently
            # become a visible chromium_attached pending viewport.
            raise
        return await service.wait_for_connection(
            viewport_id=viewport_id,
            user_id=scope.user_id,
            owner_profile_id=scope.owner_profile_id,
            bound_ai_id=scope.bound_ai_id,
            timeout_ms=resolved_timeout_ms,
            poll_interval_ms=browser_timeouts.BROWSER_CONNECTION_POLL_INTERVAL_MS,
        )
    if _browser_session_is_connected(browser_session) is False:
        return await service.wait_for_connection(
            viewport_id=viewport_id,
            user_id=scope.user_id,
            owner_profile_id=scope.owner_profile_id,
            bound_ai_id=scope.bound_ai_id,
            timeout_ms=resolved_timeout_ms,
            poll_interval_ms=browser_timeouts.BROWSER_CONNECTION_POLL_INTERVAL_MS,
        )
    return browser_session, surface_session


def _is_pending_visible_browser_session(session: dict[str, Any]) -> bool:
    if _normalize_id(session.get("attachment")) != "visible":
        return False
    if session.get("is_connected") is True:
        return False
    status = _normalize_id(session.get("status"))
    return status == "pending" or session.get("is_connected") is False


def _browser_session_cleanup_target(session: dict[str, Any]) -> str | None:
    return (
        _normalize_id(session.get("browser_session_id"))
        or _normalize_id(session.get("surface_session_id"))
        or _normalize_id(session.get("session_id"))
        or _normalize_id(session.get("viewport_id"))
    )


def _browser_scope_diagnostic_summary(diagnostics: Any) -> dict[str, Any] | None:
    """Return compact, non-sensitive scope diagnostics for default browser responses.

    Full scope diagnostics include owner/user/session candidate metadata and can be
    large.  Default compact responses keep only counts/booleans; callers that need
    raw diagnostics must opt in with include_scope_diagnostics=true.
    """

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


def _attach_scope_diagnostics_or_summary(
    response: dict[str, Any],
    diagnostics: Any,
    *,
    include_scope_diagnostics: bool,
) -> None:
    if not isinstance(diagnostics, dict):
        return
    if include_scope_diagnostics:
        response["scope_diagnostics"] = diagnostics
        return
    summary = _browser_scope_diagnostic_summary(diagnostics)
    if summary:
        existing = response.get("diagnostic_summary")
        if isinstance(existing, dict):
            response["diagnostic_summary"] = {**existing, **summary}
        else:
            response["diagnostic_summary"] = summary


def _storage_data_key(value: Any) -> str | None:
    """Return user-authored browser storage/cookie key text without identifier casing changes."""

    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


def _normalize_cookie_storage_params(params: dict[str, Any], *, kind: str) -> dict[str, Any]:
    area = _normalize_id(params.get("area") or params.get("storage") or params.get("type") or "localStorage") or "localStorage"
    if area.lower() not in {"cookie", "cookies"}:
        return params
    normalized = dict(params)
    normalized["area"] = "cookies"
    normalized_kind = (kind or "").lower()
    structured_value = normalized.get("value")
    if normalized_kind == "set" and isinstance(structured_value, dict):
        cookie_payload = dict(structured_value)
        for source_key, target_key in (
            ("name", "name"),
            ("key", "key"),
            ("url", "url"),
            ("domain", "domain"),
            ("path", "path"),
            ("secure", "secure"),
            ("httpOnly", "http_only"),
            ("http_only", "http_only"),
            ("sameSite", "same_site"),
            ("same_site", "same_site"),
            ("expires", "expires"),
        ):
            if source_key in cookie_payload and target_key not in normalized:
                normalized[target_key] = cookie_payload[source_key]
        if "value" in cookie_payload:
            normalized["value"] = cookie_payload["value"]
    storage_key = _storage_data_key(normalized.get("storage_key"))
    if storage_key is not None and "key" not in normalized:
        normalized["key"] = storage_key
    name = _storage_data_key(normalized.get("name")) or _storage_data_key(normalized.get("key"))
    if name is not None:
        normalized.setdefault("name", name)
        normalized.setdefault("key", name)
    if "httpOnly" in normalized and "http_only" not in normalized:
        normalized["http_only"] = normalized["httpOnly"]
    if "sameSite" in normalized and "same_site" not in normalized:
        normalized["same_site"] = normalized["sameSite"]
    return normalized


async def _clear_scoped_pending_visible_browser_sessions(
    *,
    service: BrowserAuthorityService,
    sessions: list[dict[str, Any]],
    scope: BrowserToolScope,
    exclude_viewport_id: str | None = None,
) -> None:
    normalized_exclude_viewport_id = _normalize_id(exclude_viewport_id)
    targets: list[str] = []
    seen_targets: set[str] = set()
    for session in sessions:
        if not isinstance(session, dict) or not _is_pending_visible_browser_session(session):
            continue
        if (
            normalized_exclude_viewport_id is not None
            and _normalize_id(session.get("viewport_id")) == normalized_exclude_viewport_id
        ):
            continue
        target_id = _browser_session_cleanup_target(session)
        if target_id is None or target_id in seen_targets:
            continue
        seen_targets.add(target_id)
        targets.append(target_id)

    for target_id in targets:
        try:
            closed = bool(
                await service.stop_session(
                    target_id,
                    user_id=scope.user_id,
                    owner_profile_id=scope.owner_profile_id,
                    bound_ai_id=scope.bound_ai_id,
                )
            )
        except Exception:
            logger.warning(
                "Failed to clear previous pending visible browser session before provisioning a fresh visible runtime: %s",
                target_id,
                exc_info=True,
            )
            continue
        if not closed:
            logger.warning(
                "Could not clear previous pending visible browser session before provisioning a fresh visible runtime: %s",
                target_id,
            )


def _runtime_capability_hint(runtime_mode: Any) -> dict[str, Any] | None:
    normalized = _normalize_id(runtime_mode)
    if normalized is None:
        return None
    hint = _BROWSER_RUNTIME_CAPABILITY_HINTS.get(normalized)
    if not isinstance(hint, dict):
        return None
    payload = dict(hint)
    if normalized == "chromium_attached":
        payload.setdefault("runtime_fingerprint", browser_runtime_fingerprint())
    return payload


def _attach_runtime_capability_hint(payload: dict[str, Any]) -> None:
    hint = _runtime_capability_hint(payload.get("runtime_mode"))
    if hint:
        payload.setdefault("runtime_capability_hint", hint)


def _browser_url_domain(url: Any) -> str | None:
    return browser_result_projection.browser_url_domain(url)


def _extract_discovery_page_state(live_state_payload: dict[str, Any] | None) -> dict[str, Any] | None:
    return browser_result_projection.extract_discovery_page_state(live_state_payload)


def _attach_discovery_page_identity(enriched: dict[str, Any], live_state_payload: dict[str, Any] | None) -> None:
    page = _extract_discovery_page_state(live_state_payload)
    if not page:
        return
    for source_key, target_key in (
        ("url", "current_url"),
        ("title", "current_title"),
        ("target_id", "current_target_id"),
    ):
        if source_key in page:
            enriched.setdefault(target_key, page[source_key])
    existing = enriched.get("current_page")
    if isinstance(existing, dict):
        merged = {**page, **existing}
    else:
        merged = page
    enriched["current_page"] = merged


def _annotate_discovered_sessions(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    annotated: list[dict[str, Any]] = []
    for session in sessions:
        enriched = {key: value for key, value in dict(session).items() if not str(key).startswith("_")}
        enriched.pop("runtime_capability_hint", None)
        if not enriched.get("is_connected") and enriched.get("recommended_next_action") == "reuse_connected_session":
            enriched.pop("recommended_next_action")
        if enriched.get("is_connected"):
            enriched.setdefault("recommended_next_action", "reuse_connected_session")
        elif enriched.get("status") == "pending":
            enriched.setdefault("recommended_next_action", "stop_or_reuse_pending_session")
        else:
            enriched.setdefault("recommended_next_action", "check_browser_runtime")
        annotated.append(enriched)
    return annotated


def _is_visible_discovery_health_probe_candidate(session: dict[str, Any]) -> bool:
    if session.get("health_probe_exempt") is True or session.get("source") == "studio_viewport_registry":
        return False
    if _normalize_id(session.get("attachment")) != "visible":
        return False
    if session.get("is_connected") is not True:
        return False
    return _normalize_id(session.get("browser_session_id")) is not None


def _live_probe_error_text(live_state_payload: dict[str, Any] | None) -> str | None:
    if not isinstance(live_state_payload, dict):
        return None
    for key in ("error", "message"):
        value = live_state_payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    payload = live_state_payload.get("payload")
    if isinstance(payload, dict):
        for key in ("error", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _visible_live_probe_indicates_closed(live_state_payload: dict[str, Any] | None) -> bool:
    if not isinstance(live_state_payload, dict):
        return False
    if live_state_payload.get("success") is not False:
        return False
    error_text = (_live_probe_error_text(live_state_payload) or "").lower()
    return any(
        marker in error_text
        for marker in (
            "connection closed",
            "not connected",
            "target closed",
            "browser has disconnected",
            "session closed",
            "session not running",
            "websocket closed",
        )
    )


def _compact_discovery_live_probe(live_state_payload: dict[str, Any] | None) -> dict[str, Any]:
    error_text = _live_probe_error_text(live_state_payload)
    compact: dict[str, Any] = {
        "success": bool(isinstance(live_state_payload, dict) and live_state_payload.get("success") is not False),
    }
    if error_text:
        compact["error"] = error_text[:500]
    if isinstance(live_state_payload, dict):
        kind = live_state_payload.get("kind")
        if isinstance(kind, str) and kind:
            compact["kind"] = kind
    return compact


async def _apply_discovery_live_health_probe(
    *,
    service: BrowserAuthorityService,
    sessions: list[dict[str, Any]],
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    probe_limit: int,
) -> list[dict[str, Any]]:
    """Read-only control-channel health check for visible Chromium discovery.

    Discovery can merge persisted/runtime metadata that still says connected after
    the visible Desktop/Studio bridge has closed.  A bounded get_state probe keeps
    discover recommendations from advertising stale sessions as reusable while
    preserving the owner/bound-AI scope used by normal status/action calls.
    """

    enriched_sessions = [dict(session) for session in sessions]
    if probe_limit <= 0:
        return enriched_sessions

    candidates: list[tuple[int, dict[str, Any], str]] = []
    for index, enriched in enumerate(enriched_sessions):
        if len(candidates) >= probe_limit:
            break
        if not _is_visible_discovery_health_probe_candidate(enriched):
            continue
        browser_session_id = _normalize_id(enriched.get("browser_session_id"))
        if browser_session_id is not None:
            candidates.append((index, enriched, browser_session_id))

    async def _probe_one(
        index: int,
        enriched: dict[str, Any],
        browser_session_id: str,
    ) -> tuple[int, dict[str, Any]]:
        live_state_payload: dict[str, Any] | None = None
        try:
            runtime_scope = _runtime_scope_for_resolved_target(scope, enriched)
            live_state = await service.get_state(
                browser_session_id,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
                timeout_ms=int(
                    getattr(browser_timeouts, "BROWSER_DISCOVERY_HEALTH_PROBE_TIMEOUT_MS", 1000)
                ),
            )
            to_dict = getattr(live_state, "to_dict", None)
            if callable(to_dict):
                candidate = to_dict()
                if isinstance(candidate, dict):
                    live_state_payload = candidate
        except Exception as exc:
            live_state_payload = {"success": False, "error": str(exc)}
        _attach_discovery_page_identity(enriched, live_state_payload)
        if _visible_live_probe_indicates_closed(live_state_payload):
            enriched["is_connected"] = False
            enriched["status"] = "stale_control_channel"
            enriched["health_state"] = "stale_control_channel"
            enriched["recommended_next_action"] = _VISIBLE_NOT_CONNECTED_NEXT_ACTION
            enriched["recovery"] = {
                **_connection_recovery(enriched),
                "safe_retry": True,
                "next_action": _VISIBLE_NOT_CONNECTED_NEXT_ACTION,
            }
        elif isinstance(live_state_payload, dict) and live_state_payload.get("success") is False:
            enriched.setdefault("health_state", "live_probe_failed")
            enriched.setdefault("recommended_next_action", "check_browser_runtime")
        if isinstance(live_state_payload, dict) and live_state_payload.get("success") is False:
            enriched["live_probe"] = _compact_discovery_live_probe(live_state_payload)
        return index, enriched

    if candidates:
        for index, enriched in await asyncio.gather(
            *(_probe_one(index, enriched, browser_session_id) for index, enriched, browser_session_id in candidates)
        ):
            enriched_sessions[index] = enriched
    return enriched_sessions


def _compact_discovery_session_payload(session: dict[str, Any]) -> dict[str, Any]:
    payload = _prune_browser_session_payload(
        {key: value for key, value in dict(session).items() if value is not None},
        parent_key="sessions",
    )
    if payload.get("status") == "pending" or payload.get("is_connected") is False:
        payload.pop("current_url", None)
        payload.pop("current_title", None)
        payload.pop("current_target_id", None)
    return payload


def _annotate_discovered_sessions_with_mode(
    sessions: list[dict[str, Any]],
    *,
    compact: bool,
) -> list[dict[str, Any]]:
    normalized_sessions = _annotate_discovered_sessions(sessions)
    if not compact:
        return normalized_sessions
    return [_compact_discovery_session_payload(session) for session in normalized_sessions]


def _requested_discovery_ids(
    *,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
) -> set[str]:
    return browser_target_resolution.requested_discovery_ids(
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
    )


def _session_matches_requested_discovery_ids(
    session: dict[str, Any],
    requested_ids: set[str],
) -> bool:
    return browser_target_resolution.session_matches_requested_discovery_ids(
        session,
        requested_ids,
    )


def _summarize_discovery_counts(sessions: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total": len(sessions),
        "connected": sum(1 for session in sessions if session.get("is_connected")),
        "pending": sum(1 for session in sessions if session.get("status") == "pending"),
    }


def _summarize_discovery_runtime_capabilities(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    capabilities: dict[str, Any] = {}
    runtime_modes = {
        normalized
        for normalized in (_normalize_id(session.get("runtime_mode")) for session in sessions)
        if normalized is not None
    }
    for runtime_mode in sorted(runtime_modes):
        hint = _runtime_capability_hint(runtime_mode)
        if hint:
            capabilities[runtime_mode] = hint
    return capabilities or None


def _build_discovery_response(
    *,
    action: str,
    sessions: list[dict[str, Any]],
    compact: bool,
    page_size: int,
    ok: bool = True,
    error: str | None = None,
    ambiguity: str | None = None,
) -> dict[str, Any]:
    returned_sessions = sessions[:page_size]
    response: dict[str, Any] = {
        "ok": ok,
        "action": action,
        "counts": _summarize_discovery_counts(sessions),
        "sessions": _annotate_discovered_sessions_with_mode(returned_sessions, compact=compact),
        "page_size": page_size,
        "returned_count": len(returned_sessions),
        "truncated": len(returned_sessions) < len(sessions),
    }
    runtime_capabilities = _summarize_discovery_runtime_capabilities(returned_sessions)
    if runtime_capabilities:
        response["runtime_capabilities"] = runtime_capabilities
    if error:
        response["error"] = error
    if ambiguity:
        response["ambiguity"] = ambiguity
    return response


def _build_discovery_pending_response(
    *,
    action: str,
    sessions: list[dict[str, Any]],
    compact: bool,
    page_size: int,
    selected_session: dict[str, Any],
    diagnostics: dict[str, Any] | None = None,
    include_scope_diagnostics: bool = False,
) -> dict[str, Any]:
    response = _build_discovery_response(
        action=action,
        sessions=sessions,
        compact=compact,
        page_size=page_size,
    )
    browser_session_payload = {
        "browser_session_id": selected_session.get("browser_session_id"),
        "surface_session_id": selected_session.get("surface_session_id"),
        "viewport_id": selected_session.get("viewport_id") or selected_session.get("session_id"),
        "status": selected_session.get("status"),
        "is_connected": selected_session.get("is_connected"),
        "attachment": selected_session.get("attachment"),
        "runtime_mode": selected_session.get("runtime_mode"),
        "current_url": selected_session.get("current_url"),
        "current_title": selected_session.get("current_title"),
        "current_target_id": selected_session.get("current_target_id"),
    }
    surface_session_payload = {
        "surface_session_id": selected_session.get("surface_session_id"),
        "browser_session_id": selected_session.get("browser_session_id"),
        "viewport_id": selected_session.get("viewport_id") or selected_session.get("session_id"),
        "attachment": selected_session.get("attachment"),
        "runtime_mode": selected_session.get("runtime_mode"),
        "user_id": selected_session.get("user_id"),
        "owner_profile_id": selected_session.get("owner_profile_id"),
        "bound_ai_id": selected_session.get("bound_ai_id"),
    }
    response["browser_session"] = (
        _compact_browser_session_shell(browser_session_payload) if compact else browser_session_payload
    )
    response["surface_session"] = _compact_session_shell(surface_session_payload) if compact else surface_session_payload
    response["recovery"] = _connection_recovery(browser_session_payload)
    viewport = _normalize_id(browser_session_payload.get("viewport_id"))
    if viewport:
        response["viewport_id"] = viewport
        response["recovery"]["viewport_id"] = viewport
    pending = _to_visible_connection_pending_response(response)
    _attach_scope_diagnostics_or_summary(
        pending,
        diagnostics,
        include_scope_diagnostics=include_scope_diagnostics,
    )
    return pending


def _compact_session_shell(payload: dict[str, Any]) -> dict[str, Any]:
    return browser_result_projection.compact_session_shell(payload)


def _compact_browser_session_shell(payload: dict[str, Any]) -> dict[str, Any]:
    return browser_result_projection.compact_browser_session_shell(payload)


def _pop_display_snapshot_from_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    return browser_result_projection.pop_display_snapshot_from_payload(payload)


def _strip_inline_screenshot_payload(value: Any) -> Any:
    return browser_result_projection.strip_inline_screenshot_payload(value)


def _is_browser_model_visible_content_part(part: Any) -> bool:
    return browser_result_projection.is_browser_model_visible_content_part(part)


def _collect_browser_model_content_parts(value: Any) -> list[dict[str, Any]]:
    return browser_result_projection.collect_browser_model_content_parts(value)


def _strip_browser_model_content_parts(value: Any) -> Any:
    return browser_result_projection.strip_browser_model_content_parts(value)


def _strip_browser_overview_nested_output_segments(value: Any) -> Any:
    return browser_result_projection.strip_browser_overview_nested_output_segments(value)


def _element_rect_from_action_result(result_payload: dict[str, object]) -> dict[str, float] | None:
    return browser_element_screenshot.element_rect_from_action_result(result_payload)


def _element_rect_moved(before: dict[str, float], after: dict[str, float] | None) -> bool:
    return browser_element_screenshot.element_rect_moved(before, after)


def _collect_browser_coordinate_frame(value: object) -> dict[str, object] | None:
    return browser_result_projection.collect_browser_coordinate_frame(value)


def _collect_browser_element_capture(value: object) -> dict[str, object] | None:
    return browser_result_projection.collect_browser_element_capture(value)


def _append_browser_model_content(response: dict[str, Any], content_parts: list[dict[str, Any]]) -> None:
    browser_result_projection.append_browser_model_content(response, content_parts)


def _take_output_segments(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return browser_result_projection.take_output_segments(payload)


def _dedupe_browser_output_segments(output_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return browser_result_projection.dedupe_browser_output_segments(output_segments)


def _promote_browser_output_segments(result_payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return browser_result_projection.promote_browser_output_segments(result_payload)


def _append_browser_output_segments(response: dict[str, Any], output_segments: list[dict[str, Any]]) -> None:
    browser_result_projection.append_browser_output_segments(response, output_segments)


def _summarize_browser_screenshot_success(result_payload: dict[str, Any]) -> dict[str, Any]:
    return browser_result_projection.summarize_browser_screenshot_success(result_payload)


def _summarize_browser_screenshot_failure(raw_result: dict[str, Any]) -> dict[str, Any]:
    return browser_result_projection.summarize_browser_screenshot_failure(raw_result)


def _repeated_frame_fact(result_payload: dict[str, Any]) -> str | None:
    """Return the repeated-frame note when this capture repeated the previous pixels.

    The adapter annotates its own artifact payload, which lands either at the top
    level or nested under ``payload`` depending on the projection step. Both are
    checked so the fact survives projection.
    """
    if not isinstance(result_payload, dict):
        return None
    candidates = [result_payload]
    nested = result_payload.get("payload")
    if isinstance(nested, dict):
        candidates.append(nested)
    for candidate in candidates:
        if not candidate.get("repeated_frame"):
            continue
        note = candidate.get("frame_freshness_note")
        if isinstance(note, str) and note.strip():
            return note
        return (
            "These pixels are byte-identical to the previous screenshot of this session, so "
            "they may be a stale repaint rather than the current page. Confirm page state "
            "with browser.snapshot or browser.extract before concluding that work is still "
            "in progress."
        )
    return None


def _screenshot_summary(success: bool, result_payload: dict[str, Any]) -> str:
    if not success:
        return "Browser screenshot capture failed."
    if _repeated_frame_fact(result_payload) is not None:
        return (
            "Browser screenshot captured, but it repeated the previous frame pixel for pixel "
            "and may be stale. Confirm page state before concluding work is still in progress."
        )
    return "Browser screenshot captured."


def _browser_navigation_failure_code(result_payload: dict[str, Any]) -> str:
    return browser_result_projection.browser_navigation_failure_code(result_payload)


_SCREENSHOT_EVIDENCE_VALUES = {"auto", "off", "after"}
_AFTER_PROJECTION_KEYS = {"snapshot", "extract", "state"}


def _normalize_screenshot_evidence_policy(options: dict[str, Any] | None, *, default: str = "auto") -> str:
    if not isinstance(options, dict):
        return default
    evidence = options.get("evidence")
    if not isinstance(evidence, dict):
        return default
    raw_policy = _normalize_id(evidence.get("screenshot"))
    if raw_policy is None:
        return default
    policy = raw_policy.lower()
    if policy not in _SCREENSHOT_EVIDENCE_VALUES:
        raise ValueError("options.evidence.screenshot must be one of auto, off, or after")
    return policy


async def _attach_browser_screenshot_evidence(
    *,
    service: BrowserAuthorityService,
    response: dict[str, Any],
    browser_session_id: str,
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    options: dict[str, Any] | None,
    action: str,
    target: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if action == "screenshot":
        return response
    screenshot_policy = _normalize_screenshot_evidence_policy(options)
    if screenshot_policy != "off":
        try:
            screenshot_result = await service.screenshot(
                browser_session_id,
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
                operator_ai_id=scope.operator_ai_id,
                policy=policy,
                **({"params": dict(target)} if target else {}),
            )
        except Exception as exc:  # pragma: no cover - defensive guard for live browser transports
            response.setdefault("evidence_error", {})["screenshot"] = {
                "success": False,
                "error": {"code": "browser_screenshot_failed", "message": str(exc)},
            }
        else:
            raw_result = _strip_inline_screenshot_payload(screenshot_result.to_dict())
            if screenshot_result.success:
                result_payload, output_segments = _promote_browser_output_segments(raw_result)
                response.setdefault("evidence", {})["screenshot"] = _summarize_browser_screenshot_success(result_payload)
                if action != "sequence":
                    _append_browser_model_content(response, _collect_browser_model_content_parts(result_payload))
                _append_browser_output_segments(response, output_segments)
            else:
                response.setdefault("evidence_error", {})["screenshot"] = _summarize_browser_screenshot_failure(raw_result)
    return await _attach_browser_after_projections(
        service=service,
        response=response,
        browser_session_id=browser_session_id,
        scope=scope,
        policy=policy,
        options=options,
        action=action,
        target=target,
    )


def _normalize_after_projection_request(options: dict[str, Any] | None) -> dict[str, Any]:
    return browser_result_projection.normalize_after_projection_request(options)


def _compact_after_snapshot_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return browser_result_projection.compact_after_snapshot_payload(payload)


def _compact_after_extract_result(result: Any) -> dict[str, Any]:
    return browser_result_projection.compact_after_extract_result(result)


def _compact_after_state_result(result_payload: dict[str, Any]) -> dict[str, Any]:
    return browser_result_projection.compact_after_state_result(result_payload)


async def _attach_browser_after_projections(
    *,
    service: BrowserAuthorityService,
    response: dict[str, Any],
    browser_session_id: str,
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    options: dict[str, Any] | None,
    action: str,
    target: dict[str, Any] | None = None,
) -> dict[str, Any]:
    after_request = _normalize_after_projection_request(options)
    if not after_request:
        return response
    projections = response.setdefault("after", {})
    errors = response.setdefault("after_errors", {})
    target_kwargs = dict(target or {})

    if "state" in after_request and action != "get_state":
        try:
            state_result = await service.get_state(
                browser_session_id,
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
                operator_ai_id=scope.operator_ai_id,
                policy=policy,
                **target_kwargs,
            )
            projections["state"] = _compact_after_state_result(state_result.to_dict())
        except Exception as exc:  # pragma: no cover - live transport defensive guard
            errors["state"] = {"code": "browser_after_state_failed", "message": str(exc)}

    if "snapshot" in after_request and action != "snapshot":
        snapshot_options = after_request.get("snapshot") if isinstance(after_request.get("snapshot"), dict) else {}
        try:
            refs_mode_value = _normalize_id(snapshot_options.get("refs_mode")) or "role"
            if refs_mode_value not in {"role", "semantic"}:
                raise ValueError("options.after.snapshot.refs_mode must be 'role' or 'semantic'")
            snapshot_max_chars = resolve_browser_text_max_chars(
                snapshot_options.get("max_chars"),
                default=BROWSER_DEFAULT_TEXT_MAX_CHARS,
            )
            snapshot = await service.snapshot(
                browser_session_id,
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
                operator_ai_id=scope.operator_ai_id,
                policy=policy,
                options=BrowserSnapshotOptions(
                    interactive=bool(snapshot_options.get("interactive", False)),
                    compact=bool(snapshot_options.get("compact", True)),
                    depth=int(snapshot_options.get("depth", 6)),
                    max_chars=snapshot_max_chars,
                    refs_mode=BrowserRefsMode(refs_mode_value),
                ),
                **target_kwargs,
            )
            projections["snapshot"] = _compact_after_snapshot_payload(snapshot.to_dict())
        except Exception as exc:  # pragma: no cover - live transport defensive guard
            errors["snapshot"] = {"code": "browser_after_snapshot_failed", "message": str(exc)}

    if "extract" in after_request and action != "extract":
        extract_options = after_request.get("extract") if isinstance(after_request.get("extract"), dict) else {}
        try:
            extract_kind = _normalize_id(extract_options.get("kind")) or "visible_text"
            extract_limit = resolve_browser_result_limit_from_sources(
                extract_options.get("limit"),
                extract_options,
                default=BROWSER_DEFAULT_EXTRACT_LIMIT,
            )
            extract_max_chars = resolve_browser_text_max_chars_from_sources(
                extract_options.get("max_chars"),
                extract_options,
                default=BROWSER_DEFAULT_TEXT_MAX_CHARS,
            )
            result = await service.extract(
                browser_session_id,
                BrowserExtractKind(extract_kind),
                limit=extract_limit,
                max_chars=extract_max_chars,
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
                operator_ai_id=scope.operator_ai_id,
                policy=policy,
                **target_kwargs,
            )
            projections["extract"] = _compact_after_extract_result(result)
        except Exception as exc:  # pragma: no cover - live transport defensive guard
            errors["extract"] = {"code": "browser_after_extract_failed", "message": str(exc)}

    if not projections:
        response.pop("after", None)
    if not errors:
        response.pop("after_errors", None)
    return response


def _browser_external_content(kind: str) -> dict[str, Any]:
    return browser_result_projection.browser_external_content(kind)


def _wrap_browser_untrusted_content(*, kind: str, text: Any) -> str | None:
    return browser_result_projection.wrap_browser_untrusted_content(kind=kind, text=text)


def _extract_browser_result_text(result: Any) -> str | None:
    return browser_result_projection.extract_browser_result_text(result)


def _tabs_content_text(tabs: list[dict[str, Any]]) -> str | None:
    return browser_result_projection.tabs_content_text(tabs)


def _compact_action_result_shell(result_payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    return browser_result_projection.compact_action_result_shell(result_payload)


_SEQUENCE_MAX_STEPS = 20
_SEQUENCE_TEXT_PREVIEW_CHARS = 160
_SEQUENCE_SCALAR_RESULT_CHARS = 240
_SEQUENCE_STEP_METADATA_KEYS = ("id", "label", "name")
_SEQUENCE_STEP_KIND_ALIASES = BROWSER_SEQUENCE_STEP_KIND_ALIASES
_SEQUENCE_ALLOWED_STEP_KINDS = {
    BrowserActionKind.CLICK,
    BrowserActionKind.DOUBLE_CLICK,
    BrowserActionKind.HOVER,
    BrowserActionKind.CHECK,
    BrowserActionKind.UNCHECK,
    BrowserActionKind.TYPE,
    BrowserActionKind.KEY,
    BrowserActionKind.PRESS,
    BrowserActionKind.SELECT,
    BrowserActionKind.WAIT,
    BrowserActionKind.SCROLL_INTO_VIEW,
    BrowserActionKind.SCROLL,
    BrowserActionKind.MOUSE_MOVE,
    BrowserActionKind.MOUSE_DOWN,
    BrowserActionKind.MOUSE_UP,
    BrowserActionKind.MOUSE_WHEEL,
    BrowserActionKind.KEY_DOWN,
    BrowserActionKind.KEY_UP,
    BrowserActionKind.DRAG_AND_DROP,
    BrowserActionKind.FILL,
    BrowserActionKind.UPLOAD,
    BrowserActionKind.DIALOG_ACCEPT,
    BrowserActionKind.DIALOG_DISMISS,
    BrowserActionKind.TAB_NEW,
    BrowserActionKind.TAB_CLOSE,
    BrowserActionKind.TAB_SELECT,
    BrowserActionKind.RESIZE,
    BrowserActionKind.GO_BACK,
    BrowserActionKind.GO_FORWARD,
    BrowserActionKind.RELOAD,
    BrowserActionKind.EVALUATE,
    BrowserActionKind.NAVIGATE,
    BrowserActionKind.FIND,
}
# Observation steps return page evidence to the caller instead of an adapter
# action result. Each is bounded so one sequence cannot flood the model context.
_SEQUENCE_OBSERVATION_STEP_FIELDS: dict[str, frozenset[str]] = {
    "screenshot": frozenset({"clip", "scale", "timeout_ms", "target_id", "target_generation"}),
    "snapshot": frozenset({"ref", "interactive", "compact", "depth", "max_chars", "refs_mode", "target_id", "target_generation"}),
    "extract": frozenset({"kind", "limit", "max_chars", "target_id", "target_generation"}),
}
_SEQUENCE_MAX_SCREENSHOT_STEPS = 4
_SEQUENCE_OBSERVATION_STEP_MAX_CHARS = 20_000
_SEQUENCE_OBSERVATION_TOTAL_MAX_CHARS = 60_000
_SEQUENCE_RESULT_PAYLOAD_KEYS = (
    "kind",
    "url",
    "title",
    "target_id",
    "text_excerpt",
    "text_length",
    "ready",
    "settled",
    "changed",
    "is_loading",
    # evaluate: keep "value was cut" and "no value" facts in step summaries.
    "result_truncated",
    "result_type",
)


def _extract_browser_sequence_steps(
    *,
    request: dict[str, Any] | None,
    params: dict[str, Any] | None,
) -> list[Any]:
    raw_steps = None
    if isinstance(request, dict) and isinstance(request.get("steps"), list):
        raw_steps = request.get("steps")
    if raw_steps is None and isinstance(params, dict) and isinstance(params.get("steps"), list):
        raw_steps = params.get("steps")
    if raw_steps is None:
        raise ValueError("steps is required for action=sequence")
    steps = list(raw_steps)
    if not steps:
        raise ValueError("steps must contain at least one browser action")
    if len(steps) > _SEQUENCE_MAX_STEPS:
        raise ValueError(f"sequence supports at most {_SEQUENCE_MAX_STEPS} steps")
    return steps


def _sequence_step_kind_from_payload(payload: dict[str, Any]) -> str | None:
    return resolve_browser_sequence_step_kind(payload)


def _sequence_observation_kind(step_payload: dict[str, Any]) -> str | None:
    action = step_payload.get("action")
    return action if action in _SEQUENCE_OBSERVATION_STEP_FIELDS else None


def _sequence_observation_step_payload(payload: dict[str, Any], observation: str, *, index: int) -> dict[str, Any]:
    """Validate an observation step and keep its public shape (re-preparable after the owner hop)."""
    allowed = _SEQUENCE_OBSERVATION_STEP_FIELDS[observation] | {"action", *_SEQUENCE_STEP_METADATA_KEYS}
    normalized = {key: value for key, value in payload.items() if value is not None}
    unexpected = sorted(set(normalized) - allowed)
    if unexpected:
        raise ValueError(f"steps[{index}] {observation} step does not accept: {', '.join(unexpected)}")
    normalized["action"] = observation
    if _normalize_id(normalized.get("target_id")) is not None and not _valid_target_generation(normalized.get("target_generation")):
        raise ValueError(f"steps[{index}].target_id requires target_generation from tabs")
    if observation == "screenshot":
        browser_action_request.validate_browser_feature_params("screenshot", normalized)
        return normalized
    max_chars = normalized.get("max_chars", BROWSER_DEFAULT_TEXT_MAX_CHARS)
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1 <= max_chars <= _SEQUENCE_OBSERVATION_STEP_MAX_CHARS:
        raise ValueError(f"steps[{index}].max_chars must be an integer between 1 and {_SEQUENCE_OBSERVATION_STEP_MAX_CHARS}")
    if observation == "extract":
        try:
            BrowserExtractKind(_normalize_id(normalized.get("kind")) or "")
        except ValueError:
            raise ValueError(f"steps[{index}].kind must be a supported extract kind") from None
        limit = normalized.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50):
            raise ValueError(f"steps[{index}].limit must be an integer between 1 and 50")
        return normalized
    for key in ("interactive", "compact"):
        if key in normalized and not isinstance(normalized[key], bool):
            raise ValueError(f"steps[{index}].{key} must be a boolean")
    depth = normalized.get("depth")
    if depth is not None and (isinstance(depth, bool) or not isinstance(depth, int) or depth < 0):
        raise ValueError(f"steps[{index}].depth must be a non-negative integer")
    if normalized.get("refs_mode", "role") not in {"role", "semantic"}:
        raise ValueError(f"steps[{index}].refs_mode must be role or semantic")
    if "ref" in normalized and not _normalize_id(normalized["ref"]):
        raise ValueError(f"steps[{index}].ref must be a non-empty snapshot ref")
    return normalized


def _sequence_step_payload(raw_step: Any, *, index: int) -> dict[str, Any]:
    if not isinstance(raw_step, dict):
        raise ValueError(f"steps[{index}] must be an object")
    nested_request = raw_step.get("request")
    if isinstance(nested_request, dict):
        payload = dict(nested_request)
        for meta_key in _SEQUENCE_STEP_METADATA_KEYS:
            if raw_step.get(meta_key) is not None and payload.get(meta_key) is None:
                payload[meta_key] = raw_step[meta_key]
    else:
        payload = dict(raw_step)
    forbidden = {"session_id", "browser_session_id", "viewport_id", "surface_session_id", "command", "command_params", "allow_script_execution", "owner_id", "owner_profile_id", "bound_ai_id"}
    if forbidden.intersection(raw_step) or forbidden.intersection(payload):
        raise ValueError(f"steps[{index}] cannot override session, authority, or native commands")
    payload.pop("request", None)
    normalized_kind = _sequence_step_kind_from_payload(payload)
    if normalized_kind is None:
        raise ValueError(f"steps[{index}].kind is required")
    if normalized_kind in _SEQUENCE_OBSERVATION_STEP_FIELDS:
        return _sequence_observation_step_payload(payload, normalized_kind, index=index)
    if normalized_kind == "press" and _normalize_id(raw_step.get("kind") or raw_step.get("action")) == "enter":
        payload.setdefault("key", "Enter")
        payload.setdefault("text", "Enter")
    try:
        action_kind = BrowserActionKind(normalized_kind)
    except ValueError:
        raise ValueError(f"steps[{index}].action={normalized_kind!r} is not a sequence step") from None
    if action_kind not in _SEQUENCE_ALLOWED_STEP_KINDS:
        raise ValueError(
            f"steps[{index}].kind={action_kind.value!r} is not a sequence step; "
            "run it as a separate top-level action"
        )
    payload["kind"] = action_kind.value
    payload.pop("action", None)
    step_options = dict(payload.get("options")) if isinstance(payload.get("options"), dict) else {}
    step_options.pop("after", None)
    evidence = dict(step_options.get("evidence")) if isinstance(step_options.get("evidence"), dict) else {}
    evidence["screenshot"] = "off"
    step_options["evidence"] = evidence
    payload["options"] = step_options
    payload["include_screenshot"] = False
    return payload


def _sequence_step_metadata(raw_step: Any, *, index: int) -> dict[str, Any]:
    if not isinstance(raw_step, dict):
        return {}
    metadata: dict[str, Any] = {}
    for key in _SEQUENCE_STEP_METADATA_KEYS:
        value = _normalize_id(raw_step.get(key))
        if value is not None:
            metadata[key] = value
    return metadata


def _sequence_request_intent(action_request: BrowserActionRequest) -> str | None:
    if action_request.kind is BrowserActionKind.WAIT:
        return action_request.describe_wait_condition()
    target_description = action_request.describe_target()
    if target_description:
        return target_description
    if action_request.url:
        return f"url={action_request.url!r}"
    if action_request.key:
        return f"key={action_request.key!r}"
    if action_request.text:
        return f"text_chars={len(action_request.text)}"
    if action_request.delta_y is not None or action_request.delta_x is not None:
        return f"delta_x={action_request.delta_x or 0}, delta_y={action_request.delta_y or 0}"
    return None


def _compact_sequence_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) <= _SEQUENCE_SCALAR_RESULT_CHARS:
            return value
        return {
            "type": "string",
            "chars": len(value),
            "preview": value[:_SEQUENCE_TEXT_PREVIEW_CHARS],
            "truncated": True,
        }
    if isinstance(value, list):
        return {"type": "array", "count": len(value)}
    if isinstance(value, dict):
        return {"type": "object", "keys": list(value)[:12], "key_count": len(value)}
    return {"type": type(value).__name__}


def _compact_sequence_step_result(result_payload: dict[str, Any]) -> dict[str, Any]:
    compacted, _display_snapshot = _compact_action_result_shell(result_payload)
    summary: dict[str, Any] = {}
    for key in ("kind", "error", "error_code"):
        value = compacted.get(key)
        if value is not None:
            summary[key] = value
    payload = compacted.get("payload")
    if isinstance(payload, dict):
        for key in _SEQUENCE_RESULT_PAYLOAD_KEYS:
            value = payload.get(key)
            if value is not None and value != "":
                summary[key] = value
        if "result" in payload:
            summary["result"] = _compact_sequence_scalar(payload.get("result"))
        nested_error = payload.get("error") or payload.get("error_message")
        if nested_error is not None and "error" not in summary:
            summary["error"] = nested_error
        nested_error_code = payload.get("error_code")
        if nested_error_code is not None and "error_code" not in summary:
            summary["error_code"] = nested_error_code
    return summary


def _sequence_step_summary(
    *,
    index: int,
    raw_step: Any,
    action_request: BrowserActionRequest,
    result_payload: dict[str, Any],
) -> dict[str, Any]:
    ok = result_payload.get("success") is not False and not result_payload.get("error")
    entry: dict[str, Any] = {
        "index": index,
        "kind": action_request.kind.value,
        "ok": bool(ok),
    }
    entry.update(_sequence_step_metadata(raw_step, index=index))
    intent = _sequence_request_intent(action_request)
    if intent:
        entry["intent"] = intent
    compact_result = _compact_sequence_step_result(result_payload)
    compact_result.pop("success", None)
    if compact_result.get("kind") == entry["kind"]:
        compact_result.pop("kind", None)
    payload = result_payload.get("payload")
    if action_request.kind is BrowserActionKind.FIND and isinstance(payload, dict):
        # find is inspection: its bounded matches are the step's evidence, not a scalar preview.
        compact_result.pop("result", None)
        for key in ("match_count", "items", "truncated"):
            if payload.get(key) is not None:
                compact_result[key] = payload[key]
    if compact_result:
        entry["result"] = compact_result
    error = _normalize_id(result_payload.get("error"))
    payload = result_payload.get("payload")
    if error is None and isinstance(payload, dict):
        error = _normalize_id(payload.get("error") or payload.get("error_message"))
    if error:
        entry["error"] = error
    # A step stopped by a JavaScript dialog must carry the dialog and how to continue:
    # the very next step is usually the dialog_accept/dialog_dismiss that answers it.
    if isinstance(payload, dict):
        for key in ("error_code", "dialog", "recovery", "opened_during_kait_action", "side_effect_started"):
            if payload.get(key) is not None:
                entry.setdefault(key, payload[key])
    return entry


_BROWSER_DIALOG_CONTINUABLE_ERROR_CODES = frozenset({"browser_dialog_opened", "browser_dialog_open"})
_BROWSER_DIALOG_ANSWER_KINDS = frozenset({BrowserActionKind.DIALOG_ACCEPT, BrowserActionKind.DIALOG_DISMISS})


def _sequence_continues_into_dialog_answer(
    step_summary: dict[str, Any], next_request: BrowserActionRequest | None,
) -> bool:
    """A dialog that stopped a step is answered by the step the caller already wrote."""
    return (
        _normalize_id(step_summary.get("error_code")) in _BROWSER_DIALOG_CONTINUABLE_ERROR_CODES
        and next_request is not None
        and next_request.kind in _BROWSER_DIALOG_ANSWER_KINDS
    )


def prepare_browser_action_sequence(
    *, request: dict[str, Any] | None, params: dict[str, Any] | None,
) -> list[tuple[Any, dict[str, Any], BrowserActionRequest | None]]:
    """Preflight every step before the first effect or caller-to-owner hop.

    Observation steps (screenshot/snapshot/extract) carry no action request.
    """
    prepared: list[tuple[Any, dict[str, Any], BrowserActionRequest | None]] = []
    screenshot_steps = 0
    observation_chars = 0
    for index, raw_step in enumerate(_extract_browser_sequence_steps(request=request, params=params)):
        step_payload = _sequence_step_payload(raw_step, index=index)
        observation = _sequence_observation_kind(step_payload)
        if observation is not None:
            if observation == "screenshot":
                screenshot_steps += 1
            else:
                observation_chars += int(step_payload.get("max_chars", BROWSER_DEFAULT_TEXT_MAX_CHARS))
            prepared.append((raw_step, step_payload, None))
            continue
        built_request = build_browser_action_request(
            request=step_payload,
            kind=None,
            ref=None,
            target=None,
            url=None,
            x=None,
            y=None,
            coordinate_space=None,
            basis_frame_id=None,
            button=None,
            text=None,
            key=None,
            value=None,
            values=None,
            fields=None,
            modifiers=None,
            delta_x=None,
            delta_y=None,
            time_ms=None,
            selector=None,
            text_gone=None,
            timeout_ms=None,
            fn=None,
            script=None,
            repeat=None,
            hold_ms=None,
            params=None,
            include_screenshot=False,
        )
        if raw_step.get("action") in {"tab_select", "tab_close"} and (
            not built_request.params.get("target_id") or built_request.target_generation is None
        ):
            raise ValueError(f"steps[{index}] requires target_id and target_generation from tabs")
        prepared.append((raw_step, step_payload, built_request))
    if screenshot_steps > _SEQUENCE_MAX_SCREENSHOT_STEPS:
        raise ValueError(f"sequence supports at most {_SEQUENCE_MAX_SCREENSHOT_STEPS} screenshot steps")
    if observation_chars > _SEQUENCE_OBSERVATION_TOTAL_MAX_CHARS:
        raise ValueError(
            f"sequence snapshot/extract max_chars total must be at most {_SEQUENCE_OBSERVATION_TOTAL_MAX_CHARS}"
        )
    return prepared


_SEQUENCE_POINTER_STEP_KINDS = frozenset({
    BrowserActionKind.CLICK, BrowserActionKind.DOUBLE_CLICK, BrowserActionKind.HOVER, BrowserActionKind.MOUSE_MOVE,
    BrowserActionKind.MOUSE_DOWN, BrowserActionKind.MOUSE_UP, BrowserActionKind.MOUSE_WHEEL,
})
_SEQUENCE_RELEASE_PARAM_KEYS = ("target_id", "targetId", "target_generation", "targetGeneration", "coordinate_space")
_SEQUENCE_RELEASE_TIMEOUT_SECONDS = 5.0


async def _release_sequence_held_pointer_buttons(
    *,
    service: BrowserAuthorityService,
    browser_session_id: str,
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    executed: list[tuple[dict[str, Any], BrowserActionRequest | None, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Release buttons a failed sequence pressed but never released.

    The steps that would have released them were skipped; a button left down turns every
    later move into a silent drag. Each release lands where the pointer last was.
    """
    held: dict[str, BrowserActionRequest] = {}
    anchor: tuple[dict[str, Any], BrowserActionRequest] | None = None
    for step_payload, built, summary in executed:
        if built is None or summary.get("ok") is not True or built.kind not in _SEQUENCE_POINTER_STEP_KINDS:
            continue
        button = str(built.button or "left").strip().lower()
        if built.kind is BrowserActionKind.MOUSE_DOWN:
            held[button] = built
        elif built.kind is BrowserActionKind.MOUSE_UP:
            held.pop(button, None)
        anchor = (step_payload, built)
    releases: list[dict[str, Any]] = []
    for button in held:
        assert anchor is not None
        anchor_payload, anchor_request = anchor
        release = replace(
            anchor_request, kind=BrowserActionKind.MOUSE_UP, button=button, modifiers=(), delta_x=None, delta_y=None,
            params={key: anchor_request.params[key] for key in _SEQUENCE_RELEASE_PARAM_KEYS if key in anchor_request.params},
        )
        try:
            requested_target_id = _target_id_from_payloads(request=anchor_payload, params=release.params)
            await _admit_requested_target(
                service=service, scope=scope, browser_session_id=browser_session_id,
                requested_target_id=requested_target_id, target_generation=release.target_generation, policy=policy,
            )
            result = await asyncio.wait_for(
                service.execute_action(
                    browser_session_id, release,
                    user_id=scope.user_id, owner_profile_id=scope.owner_profile_id,
                    bound_ai_id=scope.bound_ai_id, operator_ai_id=scope.operator_ai_id, policy=policy,
                ),
                timeout=_SEQUENCE_RELEASE_TIMEOUT_SECONDS,
            )
            released = {"button": button, "ok": bool(result.success)}
            if not result.success:
                released["error"] = result.error or "mouseup failed"
        except (Exception, asyncio.CancelledError) as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            released = {"button": button, "ok": False, "error": str(error) or type(error).__name__}
        releases.append(released)
    return releases


async def _execute_browser_action_sequence(
    *,
    service: BrowserAuthorityService,
    browser_session_id: str,
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    request: dict[str, Any] | None,
    params: dict[str, Any] | None,
) -> dict[str, Any]:
    prepared = prepare_browser_action_sequence(request=request, params=params)
    step_summaries: list[dict[str, Any]] = []
    executed_steps: list[tuple[dict[str, Any], BrowserActionRequest | None, dict[str, Any]]] = []
    failed_step: dict[str, Any] | None = None
    model_content_parts: list[dict[str, Any]] = []
    output_segments: list[dict[str, Any]] = []
    deferred_snapshot: Any = None
    deferred_snapshot_index: int | None = None
    deadline = time.monotonic() + float((params or {}).get("timeout_ms", 120000)) / 1000
    for index, (raw_step, step_payload, built_request) in enumerate(prepared):
        observation = _sequence_observation_kind(step_payload)

        async def execute_step() -> Any:
            assert built_request is not None
            requested_target_id = _target_id_from_payloads(request=step_payload, params=built_request.params)
            if built_request.kind not in {BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}:
                await _admit_requested_target(
                    service=service, scope=scope, browser_session_id=browser_session_id,
                    requested_target_id=requested_target_id, target_generation=built_request.target_generation,
                    policy=policy,
                )
            return await service.execute_action(
                browser_session_id, built_request,
                user_id=scope.user_id, owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id, operator_ai_id=scope.operator_ai_id,
                policy=policy,
            )

        step_kind = observation or (built_request.kind.value if built_request is not None else "unknown")
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Browser sequence deadline exceeded")
            if observation is None:
                result = await asyncio.wait_for(execute_step(), timeout=remaining)
                result_payload = _strip_inline_screenshot_payload(result.to_dict())
            else:
                observed = await asyncio.wait_for(
                    _run_sequence_observation_step(
                        service=service, browser_session_id=browser_session_id, scope=scope,
                        policy=policy, observation=observation, step_payload=step_payload,
                    ),
                    timeout=remaining,
                )
                model_content_parts.extend(observed.pop("model_content", []))
                output_segments.extend(observed.pop("output_segments", []))
                snapshot_contract = observed.pop("deferred_snapshot", None)
                if snapshot_contract is not None:
                    deferred_snapshot, deferred_snapshot_index = snapshot_contract, index
                result_payload = observed
        except (ValueError, LookupError, PermissionError, RuntimeError, TimeoutError) as error:
            result_payload = {
                "success": False, "kind": step_kind,
                "error": str(error) or "Browser sequence deadline exceeded",
                "error_code": "browser_sequence_timeout" if isinstance(error, TimeoutError) else (
                    getattr(error, "error_code", None) or "browser_sequence_step_failed"
                ),
            }
        if observation is None and built_request is not None:
            step_summary = _sequence_step_summary(
                index=index,
                raw_step=raw_step,
                action_request=built_request,
                result_payload=result_payload,
            )
        else:
            step_summary = _sequence_observation_step_summary(
                index=index, raw_step=raw_step, observation=step_kind, result_payload=result_payload,
            )
        step_summaries.append(step_summary)
        executed_steps.append((step_payload, built_request if observation is None else None, step_summary))
        if not step_summary["ok"]:
            next_request = prepared[index + 1][2] if index + 1 < len(prepared) else None
            if _sequence_continues_into_dialog_answer(step_summary, next_request):
                continue
            failed_step = step_summary
            break

    released_buttons = await _release_sequence_held_pointer_buttons(
        service=service, browser_session_id=browser_session_id, scope=scope, policy=policy, executed=executed_steps,
    ) if failed_step is not None else []

    if deferred_snapshot is not None:
        # Adopt only after every step ran: ref steps above named the pre-sequence refs.
        await service.adopt_snapshot_refs(
            browser_session_id, deferred_snapshot,
            user_id=scope.user_id, owner_profile_id=scope.owner_profile_id, bound_ai_id=scope.bound_ai_id,
        )

    succeeded = sum(1 for step in step_summaries if step.get("ok") is True)
    failed = sum(1 for step in step_summaries if step.get("ok") is False)
    skipped = len(prepared) - len(step_summaries)
    response: dict[str, Any] = {
        "ok": failed_step is None,
        "action": "sequence",
        "status": "completed" if failed_step is None else "failed",
        "counts": {
            "requested": len(prepared),
            "executed": len(step_summaries),
            "succeeded": succeeded,
            "failed": failed,
            **({"skipped": skipped} if skipped else {}),
        },
        "steps": step_summaries,
    }
    if failed_step is not None:
        response["failed_step"] = {
            key: failed_step[key]
            for key in ("index", "kind", "error", "error_code", "dialog", "recovery", "side_effect_started")
            if key in failed_step
        }
        response["error"] = failed_step.get("error") or f"Browser sequence step {failed_step.get('index')} failed"
        response["error_code"] = "browser_sequence_step_failed"
    if released_buttons:
        response["released_buttons"] = released_buttons
    if deferred_snapshot_index is not None:
        response["refs_updated_from_step"] = deferred_snapshot_index
    _append_browser_model_content(response, model_content_parts)
    if output_segments:
        _append_browser_output_segments(response, output_segments)
    return response


def _step_target_kwargs(step_payload: dict[str, Any]) -> dict[str, Any]:
    target_id = _normalize_id(step_payload.get("target_id"))
    return {"target_id": target_id, "target_generation": step_payload.get("target_generation")} if target_id else {}


async def _run_sequence_observation_step(
    *,
    service: BrowserAuthorityService,
    browser_session_id: str,
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    observation: str,
    step_payload: dict[str, Any],
) -> dict[str, Any]:
    identity = {
        "user_id": scope.user_id,
        "owner_profile_id": scope.owner_profile_id,
        "bound_ai_id": scope.bound_ai_id,
        "operator_ai_id": scope.operator_ai_id,
        "policy": policy,
    }
    if observation == "screenshot":
        result = await service.screenshot(
            browser_session_id,
            timeout_ms=step_payload.get("timeout_ms"),
            params={key: step_payload[key] for key in ("clip", "scale", "target_id", "target_generation") if key in step_payload},
            **identity,
        )
        stripped = _strip_inline_screenshot_payload(result.to_dict())
        model_content = _collect_browser_model_content_parts(stripped)
        result_payload, segments = _promote_browser_output_segments(stripped)
        result_payload = _strip_browser_model_content_parts(result_payload)
        payload = result_payload.get("payload") if isinstance(result_payload.get("payload"), dict) else {}
        step_result: dict[str, Any] = {
            "success": result.success,
            "error": result.error,
            "basis_frame_id": payload.get("basis_frame_id"),
            "coordinate_frame": _collect_browser_coordinate_frame(stripped),
            "image_attached": bool(model_content),
            "model_content": model_content,
            "output_segments": segments,
        }
        repeated_note = _repeated_frame_fact(result_payload)
        if repeated_note is not None:
            # This step result is assembled by hand, so it is a second surface that
            # the standalone screenshot branch does not cover. Measured 2026-12-07:
            # every sequence capture with a repeated pixel digest reported nothing,
            # because the annotation never reached the step summary. Carry the fact
            # here; the summary below copies it by name.
            step_result["repeated_frame"] = True
            step_result["frame_freshness"] = "repeated"
            step_result["frame_freshness_note"] = repeated_note
        return step_result
    if observation == "snapshot":
        root_ref = _normalize_id(step_payload.get("ref"))
        snapshot = await service.snapshot(
            browser_session_id,
            options=BrowserSnapshotOptions(
                interactive=bool(step_payload.get("interactive", False)),
                compact=bool(step_payload.get("compact", True)),
                depth=int(step_payload.get("depth", 6)),
                max_chars=int(step_payload.get("max_chars", BROWSER_DEFAULT_TEXT_MAX_CHARS)),
                refs_mode=BrowserRefsMode(step_payload.get("refs_mode", "role")),
            ),
            **({"root_ref": root_ref} if root_ref is not None else {"defer_ref_cache": True}),
            **_step_target_kwargs(step_payload),
            **identity,
        )
        snapshot_payload = snapshot.to_dict()
        text = snapshot_payload.pop("snapshot", None)
        for key in ("browser_session_id", "refs", "current_url", "current_title"):
            snapshot_payload.pop(key, None)
        return {
            "success": True,
            "snapshot": snapshot_payload,
            "content_text": _wrap_browser_untrusted_content(kind="snapshot", text=text),
            "deferred_snapshot": snapshot if root_ref is None else None,
        }
    extract_kind = str(_normalize_id(step_payload.get("kind")))
    result = await service.extract(
        browser_session_id,
        BrowserExtractKind(extract_kind),
        limit=int(step_payload.get("limit") or BROWSER_DEFAULT_EXTRACT_LIMIT),
        max_chars=int(step_payload.get("max_chars", BROWSER_DEFAULT_TEXT_MAX_CHARS)),
        **_step_target_kwargs(step_payload),
        **identity,
    )
    text = _extract_browser_result_text(result)
    success = not (isinstance(result, dict) and (result.get("success") is False or result.get("ok") is False))
    # Use the direct-extract projection before moving its text to the sequence's
    # single untrusted-content carrier. Otherwise preview rows and aliases bypass
    # compaction and repeat the same page text.
    compact_result = _compact_extract_result(
        result, action="extract", kind=extract_kind, page_state=None, outer_ok=success,
    ) if isinstance(result, dict) else {"value": result}
    for key in ("content", "excerpt", "text", "markdown", "external_content"):
        if isinstance(compact_result.get(key), str) and compact_result.get(key) == text:
            compact_result.pop(key, None)
    return {
        "success": success,
        "error": result.get("error") if isinstance(result, dict) else None,
        "extract_kind": extract_kind,
        "result": compact_result,
        "content_text": _wrap_browser_untrusted_content(kind="extract", text=text),
    }


def _sequence_observation_step_summary(
    *,
    index: int,
    raw_step: Any,
    observation: str,
    result_payload: dict[str, Any],
) -> dict[str, Any]:
    ok = result_payload.get("success") is not False and not result_payload.get("error")
    entry: dict[str, Any] = {"index": index, "kind": observation, "ok": bool(ok)}
    entry.update(_sequence_step_metadata(raw_step, index=index))
    # A step summary is a fixed key list, so any fact not named here is dropped no
    # matter what the step returned. ``repeated_frame`` is named because a repeated
    # capture read as a fresh one is the tool's own misreport (measured 2026-12-07).
    for key in (
        "extract_kind", "basis_frame_id", "coordinate_frame", "image_attached",
        "repeated_frame", "frame_freshness", "frame_freshness_note",
        "snapshot", "result", "content_text", "error", "error_code",
    ):
        value = result_payload.get(key)
        if value is not None:
            entry[key] = value
    return entry


def _select_discovered_browser_session(
    *,
    service: BrowserAuthorityService,
    sessions: list[dict[str, Any]],
    scope: BrowserToolScope,
) -> dict[str, Any] | None:
    return browser_target_resolution.select_discovered_browser_session(
        service=service,
        sessions=sessions,
        scope=scope,
    )


def _is_visible_chromium_transport_candidate(candidate: dict[str, Any] | None) -> bool:
    if not isinstance(candidate, dict):
        return False
    if _normalize_id(candidate.get("attachment")) != "visible":
        return False
    runtime_mode = _normalize_id(candidate.get("runtime_mode"))
    if runtime_mode == "chromium_attached":
        return True
    session_id = _normalize_id(candidate.get("session_id")) or ""
    browser_session_id = _normalize_id(candidate.get("browser_session_id")) or ""
    return session_id.startswith("chromium_browser:") or browser_session_id.startswith("browser:chromium_browser:")


def _candidate_requires_handoff_reject(
    *,
    scope: BrowserToolScope,
    candidate: dict[str, Any] | None,
) -> bool:
    if not isinstance(candidate, dict):
        return False
    if _normalize_id(scope.handoff_policy) != "handoff_required":
        return False
    if _is_visible_chromium_transport_candidate(candidate):
        return False
    requested_operator_ai_id = _normalize_id(scope.operator_ai_id)
    if requested_operator_ai_id is None:
        return False
    actual_operator_ai_id = _normalize_id(candidate.get("operator_ai_id"))
    return actual_operator_ai_id is not None and actual_operator_ai_id != requested_operator_ai_id


def _requested_start_payload(
    *,
    runtime_mode: str | None,
    cdp_url: str | None,
    profile: str | None,
    isolated_profile: str | None = None,
    headed: bool,
    use_cloud: bool,
    cloud_timeout: int | None,
    cloud_proxy_country_code: str | None,
    cloud_profile_id: str | None,
    require_visible_attachment: bool,
    stealth: dict[str, Any] | None,
    recording: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "runtime_mode": _normalize_id(runtime_mode),
        "cdp_url": _normalize_id(cdp_url),
        "profile": _normalize_id(profile),
        "isolated_profile": _normalize_id(isolated_profile),
        "headed": bool(headed),
        "use_cloud": bool(use_cloud),
        "cloud_timeout": cloud_timeout,
        "cloud_proxy_country_code": _normalize_id(cloud_proxy_country_code),
        "cloud_profile_id": _normalize_id(cloud_profile_id),
        "require_visible_attachment": bool(require_visible_attachment),
        "stealth": dict(stealth or {}),
        "recording": dict(recording or {}),
    }


def _build_start_negotiation_failure(
    *,
    action: str,
    error: str,
    requested: dict[str, Any],
    negotiation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error_msg = error
    if negotiation and "next_action" in negotiation:
        hint = negotiation["next_action"]
        if hint not in error_msg:
            error_msg = f"{error_msg.strip('.')} - {hint}"

    response: dict[str, Any] = {
        "ok": False,
        "action": action,
        "error": error_msg,
        "error_code": _START_NEGOTIATION_ERROR_CODE,
        "requested": requested,
    }
    if negotiation:
        response["negotiation"] = negotiation
    return response


def _build_visible_attachment_requirement_failure(
    *,
    action: str,
    browser_session: Any,
    surface_session: Any,
) -> dict[str, Any]:
    browser_session_payload = browser_session.to_dict()
    surface_session_payload = surface_session.to_dict()
    next_action_hint = "Use runtime_mode='chromium_attached' or disable require_visible_attachment"
    return {
        "ok": False,
        "action": action,
        "error": f"Visible attachment was required, but the selected browser runtime is detached - {next_action_hint}",
        "error_code": _VISIBLE_ATTACHMENT_ERROR_CODE,
        "browser_session": browser_session_payload,
        "surface_session": surface_session_payload,
        "negotiation": {
            "requested_attachment": "visible",
            "actual_attachment": _normalize_id(browser_session_payload.get("attachment")) or "detached",
            "actual_runtime_mode": _normalize_id(browser_session_payload.get("runtime_mode")),
            "next_action": next_action_hint,
        },
    }


def _build_start_creation_plan(
    *,
    action: str,
    runtime_mode: str | None,
    cdp_url: str | None,
    profile: str | None,
    isolated_profile: str | None = None,
    headed: bool,
    use_cloud: bool,
    cloud_timeout: int | None,
    cloud_proxy_country_code: str | None,
    cloud_profile_id: str | None,
    require_visible_attachment: bool,
    stealth: dict[str, Any] | None,
    recording: dict[str, Any] | None,
    user_browser: str | None = None,
) -> dict[str, Any]:
    normalized_runtime_mode = normalize_browser_runtime_mode(runtime_mode)
    requested = _requested_start_payload(
        runtime_mode=runtime_mode,
        cdp_url=cdp_url,
        profile=profile,
        isolated_profile=isolated_profile,
        headed=headed,
        use_cloud=use_cloud,
        cloud_timeout=cloud_timeout,
        cloud_proxy_country_code=cloud_proxy_country_code,
        cloud_profile_id=cloud_profile_id,
        require_visible_attachment=require_visible_attachment,
        stealth=stealth,
        recording=recording,
    )
    cloud_params_requested = any(
        value is not None
        for value in (cloud_timeout, _normalize_id(cloud_proxy_country_code), _normalize_id(cloud_profile_id))
    )
    selector_count = sum(
        1
        for value in (
            _normalize_id(profile) is not None,
            _normalize_id(isolated_profile) is not None,
            _normalize_id(cdp_url) is not None,
            bool(use_cloud),
        )
        if value
    )
    advanced_launch_requested = bool(stealth or recording)

    if normalized_runtime_mode not in {None, "chromium_attached", *_BROWSER_USE_RUNTIME_MODES}:
        return _build_start_negotiation_failure(
            action=action,
            error=f"Unsupported runtime_mode: {normalized_runtime_mode}",
            requested=requested,
        )

    if cloud_params_requested and not use_cloud and normalized_runtime_mode != "remote_cdp":
        return _build_start_negotiation_failure(
            action=action,
            error="cloud_timeout/cloud_proxy_country_code/cloud_profile_id require use_cloud=true or runtime_mode='remote_cdp'",
            requested=requested,
        )

    if selector_count > 1:
        return _build_start_negotiation_failure(
            action=action,
            error="Specify exactly one Browser-Use runtime selector: profile, cdp_url, or use_cloud",
            requested=requested,
        )

    if user_browser is not None and normalized_runtime_mode != "user_chrome":
        return _build_start_negotiation_failure(
            action=action,
            error="browser applies only to browser.open(runtime='user_chrome')",
            requested=requested,
        )

    def _browser_use_plan(resolved_runtime_mode: str, *, defaulted: bool, reuse_connected: bool) -> dict[str, Any]:
        config = _build_browser_use_config(
            user_chrome=resolved_runtime_mode == "user_chrome",
            user_chrome_browser=user_browser if resolved_runtime_mode == "user_chrome" else None,
            headed=headed,
            profile=profile,
            isolated_profile=isolated_profile,
            cdp_url=cdp_url,
            use_cloud=use_cloud,
            cloud_timeout=cloud_timeout,
            cloud_proxy_country_code=cloud_proxy_country_code,
            cloud_profile_id=cloud_profile_id,
            stealth=stealth,
            recording=recording,
        )
        return {
            "ok": True,
            "slot_type": "browser_use",
            "config": config,
            "runtime_mode": resolved_runtime_mode,
            "defaulted": defaulted,
            "reuse_connected": reuse_connected,
            "reuse_attachment": None,
            "reuse_signature": build_browser_use_ephemeral_reuse_signature(config),
        }

    def _attached_chromium_plan(*, defaulted: bool, reuse_connected: bool) -> dict[str, Any]:
        return {
            "ok": True,
            "slot_type": CANONICAL_VISIBLE_BROWSER_SLOT_TYPE,
            "config": None,
            "runtime_mode": "chromium_attached",
            "defaulted": defaulted,
            "reuse_connected": reuse_connected,
            "reuse_attachment": "visible" if reuse_connected else None,
        }

    if normalized_runtime_mode == "chromium_attached":
        if selector_count or advanced_launch_requested:
            return _build_start_negotiation_failure(
                action=action,
                error="runtime_mode='chromium_attached' cannot be combined with profile, cdp_url, use_cloud, stealth, or recording",
                requested=requested,
            )
        return _attached_chromium_plan(defaulted=False, reuse_connected=True)

    if normalized_runtime_mode == "managed_persistent":
        if _normalize_id(profile) is None and _normalize_id(isolated_profile) is None:
            return _build_start_negotiation_failure(
                action=action,
                error="runtime_mode='managed_persistent' requires profile",
                requested=requested,
                negotiation={
                    "runtime_mode": "managed_persistent",
                    "missing": ["profile"],
                    "runtime_capability_hint": _runtime_capability_hint("managed_persistent"),
                    "next_actions": [
                        {
                            "action": action,
                            "required": ["profile"],
                            "hint": "Retry with a managed persistent browser profile when you intentionally need a detached persistent Browser-Use session.",
                        },
                        {
                            "action": action,
                            "runtime_mode": "chromium_attached",
                            "hint": "Use the current visible viewport path for the default shared canvas/browser workflow.",
                        },
                    ],
                },
            )
        plan = _browser_use_plan("managed_persistent", defaulted=False, reuse_connected=False)
    elif normalized_runtime_mode == "user_chrome":
        if selector_count or advanced_launch_requested:
            return _build_start_negotiation_failure(
                action=action,
                error="runtime='user_chrome' drives the owner's own browser and cannot be combined with profile, cdp_url, use_cloud, stealth, or recording",
                requested=requested,
            )
        # A live session is reused; a new one uses the stored pairing without asking the owner again.
        plan = _browser_use_plan("user_chrome", defaulted=False, reuse_connected=True)
    elif normalized_runtime_mode == "existing_session":
        if _normalize_id(cdp_url) is None:
            return _build_start_negotiation_failure(
                action=action,
                error="runtime_mode='existing_session' requires cdp_url",
                requested=requested,
            )
        plan = _browser_use_plan("existing_session", defaulted=False, reuse_connected=False)
    elif normalized_runtime_mode == "remote_cdp":
        if not use_cloud:
            return _build_start_negotiation_failure(
                action=action,
                error="runtime_mode='remote_cdp' requires use_cloud=true",
                requested=requested,
            )
        plan = _browser_use_plan("remote_cdp", defaulted=False, reuse_connected=False)
    elif normalized_runtime_mode == "ephemeral":
        if selector_count:
            return _build_start_negotiation_failure(
                action=action,
                error="runtime_mode='ephemeral' cannot be combined with profile, cdp_url, or use_cloud",
                requested=requested,
            )
        plan = _browser_use_plan("ephemeral", defaulted=False, reuse_connected=True)
    elif use_cloud:
        plan = _browser_use_plan("remote_cdp", defaulted=False, reuse_connected=False)
    elif _normalize_id(cdp_url) is not None:
        plan = _browser_use_plan("existing_session", defaulted=False, reuse_connected=False)
    elif _normalize_id(profile) is not None:
        plan = _browser_use_plan("managed_persistent", defaulted=False, reuse_connected=False)
    elif advanced_launch_requested:
        plan = _browser_use_plan("ephemeral", defaulted=False, reuse_connected=True)
    else:
        # visible/default means subscribe to the user's actual Chromium viewport.
        # isolated remains an explicit Browser-Use runtime selector.
        plan = _attached_chromium_plan(defaulted=True, reuse_connected=True)

    if require_visible_attachment and plan["slot_type"] != CANONICAL_VISIBLE_BROWSER_SLOT_TYPE:
        return _build_start_negotiation_failure(
            action=action,
            error="require_visible_attachment=true is incompatible with detached Browser-Use runtimes",
            requested=requested,
            negotiation={
                "requested_attachment": "visible",
                "actual_attachment": "detached",
                "actual_runtime_mode": plan["runtime_mode"],
                "next_action": "Use runtime_mode='chromium_attached' or disable require_visible_attachment",
            },
        )
    return plan


def _browser_origin_storage_recovery() -> dict[str, Any]:
    return {
        "safe_retry": True,
        "next_action": "navigate",
        "next_actions": [
            {"action": "navigate", "required": ["url"], "hint": "Use an http(s) origin."},
            {"action": "storage", "area": "cookies", "hint": "Use cookies/session state when storage origin is opaque."},
        ],
        "hint": "localStorage/sessionStorage is unavailable on this origin. Navigate to an http(s) origin or use cookies/session state.",
    }


def _storage_origin_unavailable_response(
    *,
    action: str,
    kind: str,
    result: dict[str, Any],
) -> dict[str, Any] | None:
    error_text = _normalize_id(result.get("error")) or ""
    lowered = error_text.lower()
    area_text = str(result.get("area") or "").lower()
    if result.get("success") is not False:
        return None
    if not (
        "securityerror" in lowered
        or "opaque" in lowered
        or "access is denied" in lowered
        or "denied access" in lowered
        or "storage is disabled" in lowered
    ):
        return None
    if not ("storage" in area_text or "storage" in lowered or "origin" in lowered):
        return None
    return {
        "ok": False,
        "action": action,
        "kind": kind,
        "result": result,
        "error": error_text or "Browser origin storage is unavailable",
        "error_code": "browser_origin_storage_unavailable",
        "recovery": _browser_origin_storage_recovery(),
    }


def _connection_recovery(browser_session_payload: dict[str, Any]) -> dict[str, Any]:
    if _normalize_id(browser_session_payload.get("attachment")) == "visible":
        return {
            "reason": _VISIBLE_NOT_CONNECTED_REASON,
            "next_action": _VISIBLE_NOT_CONNECTED_NEXT_ACTION,
            "safe_retry": _SAFE_RETRY_NOT_CONNECTED,
            "hint": _VISIBLE_NOT_CONNECTED_HINT,
            "requires_visible_viewport": True,
        }
    return {
        "reason": _DETACHED_NOT_CONNECTED_REASON,
        "next_action": _DETACHED_NOT_CONNECTED_NEXT_ACTION,
        "safe_retry": _SAFE_RETRY_NOT_CONNECTED,
    }


def _is_visible_connection_pending_action(action: str) -> bool:
    return action in {"start", "open", "status"}


def _can_return_visible_connection_pending(response: dict[str, Any]) -> bool:
    recovery = response.get("recovery")
    if not isinstance(recovery, dict):
        return False
    if recovery.get("reason") != _VISIBLE_NOT_CONNECTED_REASON:
        return False
    if response.get("scope_conflict") is not None:
        return False
    return True


def _visible_connection_wait_timeout_ms() -> int:
    try:
        return max(int(getattr(browser_timeouts, "BROWSER_VISIBLE_CONNECTION_TIMEOUT_MS", 0) or 0), 0)
    except (TypeError, ValueError):
        return 0


def _to_visible_connection_pending_response(response: dict[str, Any]) -> dict[str, Any]:
    pending = dict(response)
    pending["ok"] = True
    pending["status"] = "pending_connection"
    pending["ready"] = False
    pending["pending_connection"] = True
    pending["message"] = _VISIBLE_PENDING_CONNECTION_MESSAGE
    pending.pop("error", None)
    pending.pop("error_code", None)
    recovery = pending.get("recovery")
    if isinstance(recovery, dict):
        pending["recovery"] = {
            **recovery,
            "safe_retry": True,
            "next_action": _VISIBLE_PENDING_CONNECTION_NEXT_ACTION,
            "hint": _VISIBLE_PENDING_CONNECTION_HINT,
            "wait_timeout_ms": _visible_connection_wait_timeout_ms(),
            "max_immediate_retries": 1,
            "retry_after": _VISIBLE_PENDING_CONNECTION_RETRY_AFTER,
            "do_not_poll_indefinitely": True,
            "fallback_action": _VISIBLE_PENDING_CONNECTION_FALLBACK_ACTION,
            "stop_hint": "Use browser.stop on the returned session/viewport before starting another visible runtime if this pending session is no longer needed.",
        }
    return pending


def _session_ids_from_payload(session: dict[str, Any]) -> set[str]:
    return browser_target_resolution.session_ids_from_payload(session)


def _assert_explicit_target_resolved_exactly(
    *,
    requested_ids: set[str],
    browser_session: Any,
    surface_session: Any,
) -> None:
    browser_target_resolution.assert_explicit_target_resolved_exactly(
        requested_ids=requested_ids,
        browser_session=browser_session,
        surface_session=surface_session,
    )


def _same_browser_session_id(left: str | None, right: str | None) -> bool:
    left_id = _normalize_id(left)
    right_id = _normalize_id(right)
    return left_id is not None and right_id is not None and left_id == right_id


def _target_id_from_payloads(*, request: dict[str, Any] | None, params: dict[str, Any] | None) -> str | None:
    for payload in (params, request):
        if not isinstance(payload, dict):
            continue
        for key in ("target_id", "targetId"):
            value = _normalize_id(payload.get(key))
            if value is not None:
                return value
        nested_params = payload.get("params")
        if isinstance(nested_params, dict):
            for key in ("target_id", "targetId"):
                value = _normalize_id(nested_params.get(key))
                if value is not None:
                    return value
    return None


def _valid_target_generation(value: object) -> bool:
    return type(value) is int and value > 0


async def _admit_requested_target(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    browser_session_id: str,
    requested_target_id: str | None,
    target_generation: object,
    policy: Any,
) -> bool:
    """Admit an explicit tab. Returns True when it may run as a background tab.

    With its enumeration generation, an explicit tab may be any open tab: the runtime
    validates that exact tab and generation before a side effect, so a closed or
    replaced tab never inherits the command. Without a generation, the established
    contract stands: the id must name the currently selected tab.
    """
    if _normalize_id(requested_target_id) is None:
        return False
    if _valid_target_generation(target_generation):
        return True
    await _assert_requested_target_id_matches_current_target(
        service=service, scope=scope, browser_session_id=browser_session_id,
        requested_target_id=requested_target_id, policy=policy,
    )
    return False


async def _explicit_target_kwargs(
    params: dict[str, Any] | None,
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    browser_session_id: str,
    policy: Any,
) -> dict[str, Any]:
    target_id = _target_id_from_payloads(request=None, params=params)
    generation = (params or {}).get("target_generation", (params or {}).get("targetGeneration"))
    background = await _admit_requested_target(
        service=service, scope=scope, browser_session_id=browser_session_id,
        requested_target_id=target_id, target_generation=generation, policy=policy,
    )
    return {"target_id": target_id, "target_generation": generation} if background else {}


def _background_target_kwargs(params: dict[str, Any] | None) -> dict[str, Any]:
    """The exact tab an admitted command ran on, for its evidence and after-projections.

    Only a target with its generation can be a background tab; without one the command
    was admitted only for the selected tab, which is what an untargeted capture observes.
    """
    target_id = _target_id_from_payloads(request=None, params=params)
    generation = (params or {}).get("target_generation", (params or {}).get("targetGeneration"))
    return {"target_id": target_id, "target_generation": generation} if target_id and _valid_target_generation(generation) else {}


async def _assert_requested_target_id_matches_current_target(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    browser_session_id: str,
    requested_target_id: str | None,
    policy: Any,
) -> None:
    normalized_requested_target_id = _normalize_id(requested_target_id)
    if normalized_requested_target_id is None:
        return
    state_result = await service.get_state(
        browser_session_id,
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        operator_ai_id=scope.operator_ai_id,
        policy=policy,
    )
    state_payload = state_result.to_dict()
    action_payload = state_payload.get("payload") if isinstance(state_payload, dict) else None
    resolved_target_id = None
    if isinstance(action_payload, dict):
        resolved_target_id = _normalize_id(action_payload.get("target_id") or action_payload.get("targetId"))
    if normalized_requested_target_id != resolved_target_id:
        raise BrowserExplicitTargetMismatch(
            requested_ids={normalized_requested_target_id},
            resolved_ids={resolved_target_id} if resolved_target_id else {browser_session_id},
        )


async def _validate_authoritative_visible_browser_session(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    browser_session_id: str,
    require_latest_eligible: bool,
) -> dict[str, Any] | None:
    try:
        resolved_browser_session, _resolved_surface_session = await service.resolve_existing_session(
            browser_session_id,
            user_id=scope.user_id,
            owner_profile_id=scope.owner_profile_id,
            bound_ai_id=scope.bound_ai_id,
        )
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Returned visible browser session is not authoritative in the current scope: {exc}",
            "error_code": "browser_session_not_authoritative",
            "browser_session_id": browser_session_id,
        }

    resolved_payload = resolved_browser_session.to_dict()
    resolved_browser_session_id = _normalize_id(resolved_payload.get("browser_session_id"))
    if resolved_browser_session_id != _normalize_id(browser_session_id):
        return {
            "ok": False,
            "error": "Returned visible browser session id resolved to a different canonical session",
            "error_code": "browser_session_not_authoritative",
            "browser_session_id": browser_session_id,
            "resolved_browser_session_id": resolved_browser_session_id,
        }
    if resolved_payload.get("is_connected") is False:
        return {
            "ok": False,
            "error": "Returned visible browser session is not connected",
            "error_code": _NOT_CONNECTED_ERROR_CODE,
            "browser_session_id": browser_session_id,
            "browser_session": resolved_payload,
        }

    sessions = await service.discover_sessions(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        allow_same_user_session_sharing=False,
    )
    matching_sessions = [session for session in sessions if browser_session_id in _session_ids_from_payload(session)]
    if not matching_sessions:
        return {
            "ok": False,
            "error": "Returned visible browser session is not registered in scoped discovery",
            "error_code": "browser_session_not_authoritative",
            "browser_session_id": browser_session_id,
            "discovered_count": len(sessions),
        }
    if require_latest_eligible:
        connected_visible_sessions = [
            session
            for session in sessions
            if session.get("is_connected") and _normalize_id(session.get("attachment")) == "visible"
        ]
        selected_candidate = _select_discovered_browser_session(
            service=service,
            sessions=connected_visible_sessions,
            scope=scope,
        )
        selected_browser_session_id = (
            _normalize_id(selected_candidate.get("browser_session_id"))
            if isinstance(selected_candidate, dict)
            else None
        )
        if not _same_browser_session_id(selected_browser_session_id, browser_session_id):
            return {
                "ok": False,
                "error": "Returned visible browser session is not the latest eligible scoped session",
                "error_code": "browser_session_not_authoritative",
                "browser_session_id": browser_session_id,
                "latest_eligible_browser_session_id": selected_browser_session_id,
            }
    return None

def _synchronize_browser_session_payload(
    browser_session_payload: dict[str, Any],
    live_state_payload: dict[str, Any],
) -> dict[str, Any]:
    result = dict(browser_session_payload)
    action_payload = live_state_payload.get("payload") if isinstance(live_state_payload, dict) else None
    if live_state_payload.get("success") is False or not isinstance(action_payload, dict):
        return result
    current_url = action_payload.get("url")
    current_title = action_payload.get("title")
    current_target_id = action_payload.get("target_id")
    if current_target_id is None:
        current_target_id = action_payload.get("targetId")
    if current_url is not None:
        result["current_url"] = current_url
    if current_title is not None:
        result["current_title"] = current_title
    if current_target_id is not None:
        result["current_target_id"] = current_target_id
    if any(value is not None for value in (current_url, current_title, current_target_id)):
        result["is_connected"] = True
    return result


def _build_connection_failure_response(
    *,
    action: str,
    browser_session: Any,
    surface_session: Any,
    error: str | None,
    viewport_id: str | None = None,
    auto_created_viewport: str | None = None,
    auto_created_viewport_owned: bool = True,
) -> dict[str, Any]:
    browser_session_payload = browser_session.to_dict()
    surface_session_payload = surface_session.to_dict()
    viewport = (
        viewport_id
        or auto_created_viewport
        or _normalize_id(browser_session_payload.get("viewport_id"))
        or _normalize_id(surface_session_payload.get("viewport_id"))
    )
    recovery = _connection_recovery(browser_session_payload)

    error_msg = error or "Browser viewport is not connected"
    hint = recovery.get("hint")
    if hint and hint not in error_msg:
        error_msg = f"{error_msg.strip('.')} - {hint}"

    response: dict[str, Any] = {
        "ok": False,
        "action": action,
        "error": error_msg,
        "error_code": _NOT_CONNECTED_ERROR_CODE,
        "browser_session": browser_session_payload,
        "surface_session": surface_session_payload,
        "recovery": recovery,
    }
    if viewport:
        response["viewport_id"] = viewport
        response["recovery"]["viewport_id"] = viewport
    if auto_created_viewport:
        response["auto_created_viewport"] = bool(auto_created_viewport_owned)
    return response


def _build_scope_conflict_summary(
    *,
    diagnostics: dict[str, Any] | None,
    scope: BrowserToolScope,
) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(diagnostics, dict):
        return None
    session_candidates = diagnostics.get("session_hint_any_scope_sessions")
    if not isinstance(session_candidates, list):
        return None

    requested_owner_profile_id = _normalize_id(scope.owner_profile_id)
    requested_bound_ai_id = _normalize_id(scope.bound_ai_id)
    requested_semantic_owner_id = _normalize_id(scope.semantic_owner_id)
    requested_operator_ai_id = _normalize_id(scope.operator_ai_id)
    requested_scope = {
        "semantic_owner_id": requested_semantic_owner_id,
        "operator_ai_id": requested_operator_ai_id,
        "owner_profile_id": requested_owner_profile_id,
        "bound_ai_id": requested_bound_ai_id,
    }
    requested_session_hint = None
    requested_payload = diagnostics.get("requested")
    if isinstance(requested_payload, dict):
        requested_session_hint = _normalize_id(requested_payload.get("session_hint"))

    for candidate in session_candidates:
        if not isinstance(candidate, dict):
            continue
        actual_owner_profile_id = _normalize_id(candidate.get("owner_profile_id"))
        actual_bound_ai_id = _normalize_id(candidate.get("bound_ai_id"))
        actual_semantic_owner_id = _normalize_id(candidate.get("semantic_owner_id"))
        actual_operator_ai_id = _normalize_id(candidate.get("operator_ai_id"))
        mismatch_fields: list[str] = []
        if requested_semantic_owner_id is not None and actual_semantic_owner_id != requested_semantic_owner_id:
            mismatch_fields.append("semantic_owner_id")
        if requested_operator_ai_id is not None and actual_operator_ai_id != requested_operator_ai_id:
            mismatch_fields.append("operator_ai_id")
        if requested_owner_profile_id is not None and actual_owner_profile_id != requested_owner_profile_id:
            mismatch_fields.append("owner_profile_id")
        if requested_bound_ai_id is not None and actual_bound_ai_id != requested_bound_ai_id:
            mismatch_fields.append("bound_ai_id")
        if (
            _is_visible_chromium_transport_candidate(candidate)
            and "semantic_owner_id" not in mismatch_fields
            and "owner_profile_id" not in mismatch_fields
        ):
            mismatch_fields = [
                field for field in mismatch_fields if field not in {"operator_ai_id", "bound_ai_id"}
            ]
        if not mismatch_fields:
            continue

        mismatch_summary = ", ".join(mismatch_fields)
        summary = (
            "A viewport/session with the same explicit identifier exists for this user in another semantic authority / operator / owner-bound "
            f"scope (mismatch: {mismatch_summary})."
        )
        return summary, {
            "requested_session_hint": requested_session_hint,
            "matching_session": {
                "session_id": candidate.get("session_id"),
                "viewport_id": candidate.get("viewport_id"),
                "browser_session_id": candidate.get("browser_session_id"),
                "surface_session_id": candidate.get("surface_session_id"),
                "attachment": candidate.get("attachment"),
                "status": candidate.get("status"),
                "is_connected": candidate.get("is_connected"),
            },
            "mismatch_fields": mismatch_fields,
            "requested": requested_scope,
            "actual": {
                "semantic_owner_id": actual_semantic_owner_id,
                "operator_ai_id": actual_operator_ai_id,
                "owner_profile_id": actual_owner_profile_id,
                "bound_ai_id": actual_bound_ai_id,
            },
            "summary": summary,
        }
    return None


async def _attach_connection_failure_scope_diagnostics(
    *,
    service: BrowserAuthorityService,
    failure_response: dict[str, Any],
    scope: BrowserToolScope,
    session_hint: str | None,
    include_scope_diagnostics: bool = False,
) -> dict[str, Any]:
    diagnostics = await service.collect_scope_diagnostics(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        session_hint=session_hint,
    )
    scoped_counts = diagnostics.get("scoped_counts") if isinstance(diagnostics, dict) else None
    process_counts = diagnostics.get("process_local_counts") if isinstance(diagnostics, dict) else None
    failure_response["diagnostic_summary"] = {
        "scoped_counts": scoped_counts if isinstance(scoped_counts, dict) else None,
        "process_local_counts": process_counts if isinstance(process_counts, dict) else None,
        "has_scope_conflict_candidates": bool((diagnostics or {}).get("session_hint_any_scope_sessions")) if isinstance(diagnostics, dict) else False,
    }
    _attach_scope_diagnostics_or_summary(
        failure_response,
        diagnostics,
        include_scope_diagnostics=include_scope_diagnostics,
    )
    scope_conflict = _build_scope_conflict_summary(diagnostics=diagnostics, scope=scope)
    if scope_conflict is not None:
        possible_root_cause, scope_conflict_payload = scope_conflict
        failure_response["possible_root_cause"] = possible_root_cause
        failure_response["scope_conflict"] = scope_conflict_payload
    elif (
        failure_response.get("auto_created_viewport") is True
        and isinstance(failure_response.get("recovery"), dict)
        and failure_response["recovery"].get("reason") == _VISIBLE_NOT_CONNECTED_REASON
    ):
        scoped_counts = diagnostics.get("scoped_counts") if isinstance(diagnostics, dict) else None
        pending_count = scoped_counts.get("pending") if isinstance(scoped_counts, dict) else None
        possible_root_cause = _AUTO_CREATED_VISIBLE_NOT_CONNECTED_ROOT_CAUSE
        if isinstance(pending_count, int):
            possible_root_cause += f" Scoped pending browser sessions in this scope: {pending_count}."
        possible_root_cause += (
            " Retry only after opening or focusing the visible browser viewport for the returned viewport_id."
        )
        failure_response["possible_root_cause"] = possible_root_cause
    return failure_response


async def _resolve_explicit_browser_session_access(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    target_session_id: str,
    allow_same_user_session_sharing: bool,
) -> tuple[Any, Any, BrowserToolScope]:
    return await browser_target_resolution.resolve_explicit_browser_session_access(
        service=service,
        scope=scope,
        target_session_id=target_session_id,
        allow_same_user_session_sharing=allow_same_user_session_sharing,
    )


async def _resolve_browser_target(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
    allow_same_user_session_sharing: bool = True,
    allow_implicit_session: bool = False,
) -> tuple[Any, Any, BrowserToolScope]:
    return await browser_target_resolution.resolve_browser_target(
        service=service,
        scope=scope,
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
        allow_same_user_session_sharing=allow_same_user_session_sharing,
        allow_implicit_session=allow_implicit_session,
        select_candidate=_select_discovered_browser_session,
    )


def _native_command_succeeded(result: dict[str, Any]) -> bool:
    return _normalize_id(result.get("error")) is None


def _browser_action_options(
    *,
    params: dict[str, Any] | None,
    request: dict[str, Any] | None,
) -> dict[str, Any]:
    return browser_action_request.browser_action_options(
        params=params,
        request=request,
    )


def build_browser_action_request(
    *,
    request: dict[str, Any] | None,
    kind: str | None,
    ref: str | None,
    target: dict[str, Any] | None,
    url: str | None,
    x: int | None,
    y: int | None,
    coordinate_space: str | None,
    button: str | None,
    text: str | None,
    key: str | None,
    value: Any | None,
    values: list[str] | tuple[str, ...] | None,
    fields: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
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
    params: dict[str, Any] | None,
    include_screenshot: bool,
    basis_frame_id: str | None = None,
) -> BrowserActionRequest:
    return browser_action_request.build_browser_action_request(
        request_type=BrowserActionRequest,
        target_type=BrowserActionTarget,
        form_field_type=BrowserFormField,
        normalize_id=_normalize_id,
        request=request,
        kind=kind,
        ref=ref,
        target=target,
        url=url,
        x=x,
        y=y,
        coordinate_space=coordinate_space,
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
        params=params,
        include_screenshot=include_screenshot,
        basis_frame_id=basis_frame_id,
    )


def _viewport_id_from_browser_discover_identifier(value: Any) -> str | None:
    text = _normalize_id(value)
    if text is None:
        return None
    if text.startswith("surface:browser:"):
        return text.removeprefix("surface:browser:") or None
    if text.startswith("browser:"):
        return text.removeprefix("browser:") or None
    return text


def _browser_action_requests_script_execution(
    *,
    action: str | None,
    kind: str | None,
    request: dict[str, Any] | None,
    params: dict[str, Any] | None = None,
) -> bool:
    """Return True when the public browser request is a canonical page-JS evaluation.

    The public tool should not ask callers to pass an internal
    allow_script_execution guard for the normal developer-automation use case.
    Raw/internal command, network, and storage mutation paths remain governed by
    their explicit internal policy wiring.
    """
    normalized_action = _normalize_id(action)
    if normalized_action == "act":
        request_kind = request.get("kind") if isinstance(request, dict) else None
        return _normalize_id(kind or request_kind) == BrowserActionKind.EVALUATE.value
    if normalized_action != "sequence":
        return False
    for raw_step in _extract_browser_sequence_steps(request=request, params=params):
        if not isinstance(raw_step, dict):
            continue
        nested_request = raw_step.get("request")
        payload = nested_request if isinstance(nested_request, dict) else raw_step
        if _sequence_step_kind_from_payload(payload) == BrowserActionKind.EVALUATE.value:
            return True
    return False


def _browser_session_id_for_chromium_viewport(viewport_id: str) -> str:
    return f"browser:{viewport_id}"


def _surface_session_id_for_chromium_viewport(viewport_id: str) -> str:
    return f"surface:browser:{viewport_id}"


def _normalize_chromium_viewport_for_browser_discover(viewport: Any) -> dict[str, Any] | None:
    if isinstance(viewport, str):
        viewport_id = viewport
        status = "connected"
        url = None
        title = None
        target_id = None
        user_id = None
        owner_profile_id = None
        bound_ai_id = None
    elif isinstance(viewport, dict):
        viewport_id = (
            viewport.get("viewport_id")
            or viewport.get("id")
            or viewport.get("browser_session_id")
            or viewport.get("surface_session_id")
            or viewport.get("session_id")
        )
        status = viewport.get("status") or viewport.get("connection_state") or "unverified_surface"
        url = viewport.get("current_url") or viewport.get("url")
        title = viewport.get("current_title") or viewport.get("title")
        target_id = viewport.get("current_target_id") or viewport.get("target_id")
        user_id = viewport.get("user_id")
        owner_profile_id = viewport.get("owner_profile_id") or viewport.get("owner_id")
        bound_ai_id = viewport.get("bound_ai_id") or viewport.get("bound_ai_instance_id")
    else:
        viewport_id = (
            getattr(viewport, "viewport_id", None)
            or getattr(viewport, "id", None)
            or getattr(viewport, "browser_session_id", None)
            or getattr(viewport, "surface_session_id", None)
            or getattr(viewport, "session_id", None)
        )
        status = getattr(viewport, "status", None) or getattr(viewport, "connection_state", None) or "unverified_surface"
        url = getattr(viewport, "current_url", None) or getattr(viewport, "url", None)
        title = getattr(viewport, "current_title", None) or getattr(viewport, "title", None)
        target_id = getattr(viewport, "current_target_id", None) or getattr(viewport, "target_id", None)
        user_id = getattr(viewport, "user_id", None)
        owner_profile_id = getattr(viewport, "owner_profile_id", None) or getattr(viewport, "owner_id", None)
        bound_ai_id = getattr(viewport, "bound_ai_id", None) or getattr(viewport, "bound_ai_instance_id", None)
    normalized_viewport_id = _viewport_id_from_browser_discover_identifier(viewport_id)
    if not normalized_viewport_id:
        return None
    normalized_status = str(status or "unverified_surface").strip().lower()
    evidence = viewport if isinstance(viewport, dict) else {
        key: getattr(viewport, key, None) for key in ("is_connected", "connected", "closed", "visible_surface_closed")
    }
    explicitly_closed = evidence.get("closed") is True or evidence.get("visible_surface_closed") is True
    is_connected = (
        normalized_status in {"connected", "running"}
        and not explicitly_closed
        and evidence.get("is_connected") is not False
        and evidence.get("connected") is not False
    )
    return {
        "session_id": normalized_viewport_id,
        "viewport_id": normalized_viewport_id,
        "browser_session_id": _browser_session_id_for_chromium_viewport(normalized_viewport_id),
        "surface_session_id": _surface_session_id_for_chromium_viewport(normalized_viewport_id),
        "runtime_mode": "chromium_attached",
        "runtime_family": "studio_chromium_viewport",
        "attachment": "visible",
        "status": normalized_status,
        "is_connected": is_connected,
        # Backward-compatible projection only; discovery counts and contracts use is_connected.
        "connected": is_connected,
        "source": "studio_viewport_registry",
        "health_probe_exempt": True,
        **({"user_id": str(user_id).strip()} if user_id is not None and str(user_id).strip() else {}),
        **(
            {"owner_profile_id": str(owner_profile_id).strip()}
            if owner_profile_id is not None and str(owner_profile_id).strip()
            else {}
        ),
        **({"bound_ai_id": str(bound_ai_id).strip()} if bound_ai_id is not None and str(bound_ai_id).strip() else {}),
        **({"current_url": url, "url": url} if url else {}),
        **({"current_title": title, "title": title} if title else {}),
        **({"current_target_id": target_id} if target_id else {}),
    }


def _collect_chromium_viewport_discovery_sessions(
    *,
    scope: BrowserToolScope | None = None,
    allow_same_user_session_sharing: bool = True,
) -> list[dict[str, Any]]:
    try:
        from kait_os_main.core.viewport.slots.chromium_browser.controller import ChromiumBrowserControllerRegistry
    except Exception:
        return []
    try:
        registry = ChromiumBrowserControllerRegistry.get_instance()
        scoped_request = scope is not None and any(
            value is not None for value in (scope.user_id, scope.owner_profile_id, scope.bound_ai_id)
        )
        get_metadata = getattr(registry, "get_connected_viewport_metadata", None)
        if scoped_request:
            # A scoped request must never fall back to raw registry ids: raw ids
            # have no user/owner identity and cannot be admitted safely.
            if not callable(get_metadata):
                return []
            viewports = get_metadata()
        elif callable(get_metadata):
            viewports = get_metadata()
        else:
            viewports = registry.get_connected_viewports()
    except Exception:
        return []
    if not viewports:
        return []
    sessions: list[dict[str, Any]] = []
    for viewport in viewports:
        normalized = _normalize_chromium_viewport_for_browser_discover(viewport)
        if not normalized:
            continue
        if scope is not None and any(value is not None for value in (scope.user_id, scope.owner_profile_id, scope.bound_ai_id)):
            actual_user_id = _normalize_id(normalized.get("user_id"))
            requested_user_id = _normalize_id(scope.user_id)
            if requested_user_id is not None and actual_user_id != requested_user_id:
                continue
            actual_owner_profile_id = _normalize_id(normalized.get("owner_profile_id"))
            requested_owner_profile_id = _normalize_id(scope.owner_profile_id)
            if (
                (not allow_same_user_session_sharing or not normalized.get("is_connected"))
                and requested_owner_profile_id is not None
                and actual_owner_profile_id != requested_owner_profile_id
            ):
                continue
            actual_bound_ai_id = _normalize_id(normalized.get("bound_ai_id"))
            requested_bound_ai_id = _normalize_id(scope.bound_ai_id)
            if (
                (not allow_same_user_session_sharing or not normalized.get("is_connected"))
                and requested_bound_ai_id is not None
                and actual_bound_ai_id != requested_bound_ai_id
            ):
                continue
        sessions.append(normalized)
    return sessions


def _discovery_session_identity_values(session: dict[str, Any]) -> set[str]:
    values = {
        _normalize_id(session.get("session_id")),
        _normalize_id(session.get("viewport_id")),
        _normalize_id(session.get("browser_session_id")),
        _normalize_id(session.get("surface_session_id")),
    }
    values.discard(None)
    return {str(value) for value in values if value}


def _merge_chromium_viewport_discovery_sessions(
    sessions: list[dict[str, Any]],
    *,
    scope: BrowserToolScope | None = None,
    allow_same_user_session_sharing: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    merged = [dict(session) for session in sessions]
    seen: set[str] = set()
    for session in merged:
        seen.update(_discovery_session_identity_values(session))

    added = 0
    for viewport_session in _collect_chromium_viewport_discovery_sessions(
        scope=scope,
        allow_same_user_session_sharing=allow_same_user_session_sharing,
    ):
        identities = _discovery_session_identity_values(viewport_session)
        if identities and identities.intersection(seen):
            if viewport_session.get("is_connected") is False:
                for existing in merged:
                    if not identities.intersection(_discovery_session_identity_values(existing)):
                        continue
                    # A current exact-scope native negative outranks a manager's
                    # transport-only projection, never a different owner/generation.
                    if all(
                        _normalize_id(existing.get(key)) is not None
                        and _normalize_id(existing.get(key)) == _normalize_id(viewport_session.get(key))
                        for key in ("user_id", "owner_profile_id")
                    ) and _normalize_id(existing.get("bound_ai_id")) == _normalize_id(viewport_session.get("bound_ai_id")):
                        existing.update(is_connected=False, connected=False, status=viewport_session["status"])
                        for key in ("recommended_next_action", "current_target_id", "current_url", "current_title", "current_page"):
                            existing.pop(key, None)
            continue
        merged.append(viewport_session)
        seen.update(identities)
        added += 1
    return merged, added


def _augment_browser_discover_response_with_chromium_viewports(response: dict[str, Any]) -> dict[str, Any]:
    """Compatibility helper for tests/legacy callers.

    Runtime discovery now merges Studio Chromium viewport sessions before response
    shaping. This post-shaping helper remains bounded and recomputes counts from
    the resulting session list instead of incrementing them blindly.
    """
    sessions = response.setdefault("sessions", [])
    if not isinstance(sessions, list):
        sessions = []
        response["sessions"] = sessions
    merged, added = _merge_chromium_viewport_discovery_sessions(
        [session for session in sessions if isinstance(session, dict)]
    )
    if not added and merged == sessions:
        return response
    response["sessions"] = merged
    response["counts"] = _summarize_discovery_counts(merged)
    response["returned_count"] = len(merged)
    response["truncated"] = bool(response.get("truncated", False))
    bridge_sources = response.setdefault("bridge_sources", [])
    if isinstance(bridge_sources, list) and "studio_chromium_viewport" not in bridge_sources:
        bridge_sources.append("studio_chromium_viewport")
    return response


def _attach_browser_discover_bridge_sources(response: dict[str, Any], added_count: int) -> dict[str, Any]:
    if added_count <= 0:
        return response
    bridge_sources = response.setdefault("bridge_sources", [])
    if isinstance(bridge_sources, list) and "studio_chromium_viewport" not in bridge_sources:
        bridge_sources.append("studio_chromium_viewport")
    return response
async def _handle_browser_discover_action(
    *,
    service: BrowserAuthorityService,
    scope: BrowserToolScope,
    policy: BrowserPolicyContract,
    normalized_action: str,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
    limit: int | None,
    compact: bool,
    include_scope_diagnostics: bool = False,
    allow_same_user_session_sharing: bool = True,
) -> dict[str, Any]:
    page_size = resolve_browser_result_limit(limit, default=BROWSER_DEFAULT_DISCOVER_LIMIT)
    sessions = await service.discover_sessions(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        allow_same_user_session_sharing=allow_same_user_session_sharing,
    )
    sessions, chromium_viewport_added_count = _merge_chromium_viewport_discovery_sessions(
        sessions,
        scope=scope,
        allow_same_user_session_sharing=allow_same_user_session_sharing,
    )
    sessions = await _apply_discovery_live_health_probe(
        service=service,
        sessions=sessions,
        scope=scope,
        policy=policy,
        probe_limit=min(
            page_size,
            int(getattr(browser_timeouts, "BROWSER_DISCOVERY_HEALTH_PROBE_LIMIT", 8)),
        ),
    )
    requested_discovery_ids = _requested_discovery_ids(
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
    )
    if not requested_discovery_ids:
        return _attach_browser_discover_bridge_sources(
            _build_discovery_response(
                action=normalized_action,
                sessions=sessions,
                compact=compact,
                page_size=page_size,
            ),
            chromium_viewport_added_count,
        )

    matching_sessions = [
        session for session in sessions if _session_matches_requested_discovery_ids(session, requested_discovery_ids)
    ]
    if matching_sessions:
        selected_candidate = _select_discovered_browser_session(
            service=service,
            sessions=matching_sessions,
            scope=scope,
        )
        if (
            isinstance(selected_candidate, dict)
            and selected_candidate.get("is_connected") is False
            and _normalize_id(selected_candidate.get("attachment")) == "visible"
            and _normalize_id(selected_candidate.get("status")) not in {"closed", "stopped", "no_browser_targets"}
        ):
            return _build_discovery_pending_response(
                action=normalized_action,
                sessions=matching_sessions,
                compact=compact,
                page_size=page_size,
                selected_session=selected_candidate,
            )
        return _attach_browser_discover_bridge_sources(
            _build_discovery_response(
                action=normalized_action,
                sessions=matching_sessions,
                compact=compact,
                page_size=page_size,
            ),
            chromium_viewport_added_count,
        )

    session_hint = browser_session_id or surface_session_id or viewport_id
    diagnostics = await service.collect_scope_diagnostics(
        user_id=scope.user_id,
        owner_profile_id=scope.owner_profile_id,
        bound_ai_id=scope.bound_ai_id,
        session_hint=session_hint,
    )
    scope_conflict = _build_scope_conflict_summary(diagnostics=diagnostics, scope=scope)
    if scope_conflict is not None:
        possible_root_cause, scope_conflict_payload = scope_conflict
        response = _build_discovery_response(
            action=normalized_action,
            sessions=[],
            compact=compact,
            page_size=page_size,
            ok=False,
            error=possible_root_cause,
        )
        response["error_code"] = "browser_scope_mismatch"
        _attach_scope_diagnostics_or_summary(
            response,
            diagnostics,
            include_scope_diagnostics=include_scope_diagnostics,
        )
        response["scope_conflict"] = scope_conflict_payload
        response["possible_root_cause"] = possible_root_cause
        return response

    session_candidates = diagnostics.get("session_hint_any_scope_sessions") if isinstance(diagnostics, dict) else None
    selected_candidate = _select_discovered_browser_session(
        service=service,
        sessions=session_candidates if isinstance(session_candidates, list) else [],
        scope=scope,
    )
    if isinstance(selected_candidate, dict):
        targeted_sessions = [selected_candidate]
        if (
            selected_candidate.get("is_connected") is False
            and _normalize_id(selected_candidate.get("attachment")) == "visible"
            and _normalize_id(selected_candidate.get("status")) not in {"closed", "stopped", "no_browser_targets"}
        ):
            return _build_discovery_pending_response(
                action=normalized_action,
                sessions=targeted_sessions,
                compact=compact,
                page_size=page_size,
                selected_session=selected_candidate,
                diagnostics=diagnostics,
                include_scope_diagnostics=include_scope_diagnostics,
            )
        response = _build_discovery_response(
            action=normalized_action,
            sessions=targeted_sessions,
            compact=compact,
            page_size=page_size,
        )
        _attach_scope_diagnostics_or_summary(
            response,
            diagnostics,
            include_scope_diagnostics=include_scope_diagnostics,
        )
        return response

    response = _build_discovery_response(
        action=normalized_action,
        sessions=[],
        compact=compact,
        page_size=page_size,
        ok=False,
        error=f"Browser session not found: {session_hint or 'requested session'}",
    )
    response["error_code"] = "browser_not_found"
    _attach_scope_diagnostics_or_summary(
        response,
        diagnostics,
        include_scope_diagnostics=include_scope_diagnostics,
    )
    return _attach_browser_discover_bridge_sources(response, chromium_viewport_added_count)


async def dispatch_browser_tool_action(
    *,
    service: BrowserAuthorityService,
    action: str,
    scope: BrowserToolScope,
    context: dict[str, Any] | None,
    viewport_id: str | None,
    browser_session_id: str | None,
    surface_session_id: str | None,
    url: str | None,
    ref: str | None,
    target: dict[str, Any] | None,
    request: dict[str, Any] | None,
    kind: str | None,
    limit: int | None,
    x: int | None,
    y: int | None,
    coordinate_space: str | None,
    button: str | None,
    text: str | None,
    key: str | None,
    value: Any | None,
    values: list[str] | tuple[str, ...] | None,
    fields: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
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
    params: dict[str, Any] | None,
    include_screenshot: bool,
    allow_script_execution: bool,
    require_visible_attachment: bool,
    allow_file_url_navigation: bool,
    include_scope_diagnostics: bool,
    allow_same_user_session_sharing: bool = True,
    snapshot_format: str | None,
    interactive: bool,
    compact: bool,
    depth: int,
    max_chars: int | None,
    refs_mode: str | None,
    runtime_mode: str | None,
    cdp_url: str | None,
    profile: str | None,
    isolated_profile: str | None = None,
    headed: bool,
    use_cloud: bool,
    cloud_timeout: int | None,
    cloud_proxy_country_code: str | None,
    cloud_profile_id: str | None,
    stealth: dict[str, Any] | None,
    recording: dict[str, Any] | None,
    command: str | None,
    command_params: dict[str, Any] | None,
    basis_frame_id: str | None = None,
    allow_implicit_session: bool = False,
    user_browser: str | None = None,
) -> dict[str, Any]:
    normalized_action = _normalize_id(action)

    if normalized_action == "get_state" and isinstance(request, dict) and request.get("browser_action_id") not in (None, ""):
        return _build_browser_operation_status_response(request.get("browser_action_id"), scope=scope)
    if normalized_action is None:
        raise ValueError("action is required")
    if normalized_action == "open" and not _normalize_id(url):
        raise ValueError("url is required for open")

    effective_allow_script_execution = bool(allow_script_execution) or _browser_action_requests_script_execution(
        action=normalized_action,
        kind=kind,
        request=request,
        params=params,
    )
    policy = build_browser_tool_policy(
        allow_script_execution=effective_allow_script_execution,
        require_visible_attachment=require_visible_attachment,
        allow_file_url_navigation=allow_file_url_navigation,
    )
    start_plan = (
        _build_start_creation_plan(
            action=normalized_action,
            runtime_mode=runtime_mode,
            cdp_url=cdp_url,
            profile=profile,
            isolated_profile=isolated_profile,
            headed=headed,
            use_cloud=use_cloud,
            cloud_timeout=cloud_timeout,
            cloud_proxy_country_code=cloud_proxy_country_code,
            cloud_profile_id=cloud_profile_id,
            require_visible_attachment=require_visible_attachment,
            stealth=stealth,
            recording=recording,
            user_browser=user_browser,
        )
        if normalized_action in {"start", "open"}
        else None
    )
    if isinstance(start_plan, dict) and start_plan.get("ok") is False:
        return start_plan

    if normalized_action == "discover":
        return await _handle_browser_discover_action(
            service=service,
            scope=scope,
            policy=policy,
            normalized_action=normalized_action,
            viewport_id=viewport_id,
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
            limit=limit,
            compact=compact,
            include_scope_diagnostics=include_scope_diagnostics,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        )

    if normalized_action in {"status", "start", "open"}:
        target_session_id = _resolve_existing_browser_session_identifier(
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
        )
        auto_created_viewport = None
        protected_slot = None
        created_viewport_owned_by_call = False
        auto_selected_browser_session_id = None
        connection_wait_timeout_ms: int | None = None
        runtime_scope: BrowserToolScope | None = None

        if target_session_id is not None:
            browser_session, surface_session, runtime_scope = await _resolve_explicit_browser_session_access(
                service=service,
                scope=scope,
                target_session_id=target_session_id,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
            )
            if normalized_action in {"start", "open"} and _browser_session_is_connected(browser_session) is False:
                connection_wait_timeout_ms = _start_connection_timeout_ms(
                    start_plan.get("slot_type") if isinstance(start_plan, dict) else None,
                    timeout_ms,
                )
                resolved_runtime_scope = _runtime_scope_for_resolved_target(scope, surface_session)
                browser_session, surface_session = await service.wait_for_connection(
                    viewport_id=service.runtime_session_id_from_any(target_session_id),
                    user_id=resolved_runtime_scope.user_id,
                    owner_profile_id=resolved_runtime_scope.owner_profile_id,
                    bound_ai_id=resolved_runtime_scope.bound_ai_id,
                    timeout_ms=connection_wait_timeout_ms,
                    poll_interval_ms=browser_timeouts.BROWSER_CONNECTION_POLL_INTERVAL_MS,
                )
        elif viewport_id:
            try:
                browser_session, surface_session, runtime_scope = await _resolve_explicit_browser_session_access(
                    service=service,
                    scope=scope,
                    target_session_id=viewport_id,
                    allow_same_user_session_sharing=allow_same_user_session_sharing,
                )
                if normalized_action in {"start", "open"} and _browser_session_is_connected(browser_session) is False:
                    connection_wait_timeout_ms = _start_connection_timeout_ms(
                        start_plan.get("slot_type") if isinstance(start_plan, dict) else None,
                        timeout_ms,
                    )
                    resolved_runtime_scope = _runtime_scope_for_resolved_target(scope, surface_session)
                    browser_session, surface_session = await service.wait_for_connection(
                        viewport_id=viewport_id,
                        user_id=resolved_runtime_scope.user_id,
                        owner_profile_id=resolved_runtime_scope.owner_profile_id,
                        bound_ai_id=resolved_runtime_scope.bound_ai_id,
                        timeout_ms=connection_wait_timeout_ms,
                        poll_interval_ms=browser_timeouts.BROWSER_CONNECTION_POLL_INTERVAL_MS,
                    )
            except LookupError:
                if (
                    normalized_action in {"start", "open"}
                    and isinstance(start_plan, dict)
                    and start_plan.get("slot_type") == "browser_use"
                    and not start_plan.get("defaulted", False)
                ):
                    created = await create_viewport(
                        slot_type="browser_use",
                        config=start_plan.get("config"),
                        session_id=viewport_id,
                        _context=_context_with_browser_scope(context, scope),
                    )
                    if not created.get("success"):
                        return _build_browser_runtime_creation_failure(action=normalized_action, created=created)
                    auto_created_viewport = _resolve_created_viewport_id(created)
                    created_viewport_owned_by_call = _created_viewport_is_owned_by_call(created)
                    connection_wait_timeout_ms = _start_connection_timeout_ms(start_plan.get("slot_type"), timeout_ms)
                    try:
                        browser_session, surface_session = await _resolve_started_session(
                            service=service,
                            viewport_id=_require_viewport_id(auto_created_viewport),
                            slot_type=start_plan.get("slot_type"),
                            scope=scope,
                            timeout_ms=connection_wait_timeout_ms,
                        )
                    except Exception:
                        if created_viewport_owned_by_call:
                            await _cleanup_auto_created_browser_session(
                                service=service,
                                viewport_id=auto_created_viewport,
                                scope=scope,
                                reason="start_resolution_failed",
                            )
                        raise
                elif normalized_action in {"start", "open"}:
                    connection_wait_timeout_ms = _start_connection_timeout_ms(
                        start_plan.get("slot_type") if isinstance(start_plan, dict) else None,
                        timeout_ms,
                    )
                    browser_session, surface_session = await _resolve_started_session(
                        service=service,
                        viewport_id=viewport_id,
                        slot_type=start_plan.get("slot_type") if isinstance(start_plan, dict) else None,
                        scope=scope,
                        timeout_ms=connection_wait_timeout_ms,
                    )
                else:
                    raise
        elif normalized_action in {"start", "open"}:
            discovered_sessions = await service.discover_sessions(
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
                allow_same_user_session_sharing=False,
            )
            assert isinstance(start_plan, dict)
            from kait_os_main.services.browser.login_control import (
                create_protected_visible_browser, protected_visible_browser_ids, protected_visible_slot,
            )

            protected_slot = (
                protected_visible_slot(scope) if start_plan["slot_type"] == CANONICAL_VISIBLE_BROWSER_SLOT_TYPE else None
            )
            eligible_ids = protected_visible_browser_ids(protected_slot) if protected_slot else None
            connected_sessions = [
                session for session in discovered_sessions if session.get("is_connected")
                and (eligible_ids is None or session.get("browser_session_id") in eligible_ids)
            ]
            eligible_connected_sessions = connected_sessions
            if not start_plan.get("reuse_connected"):
                eligible_connected_sessions = []
            elif start_plan.get("reuse_attachment") is not None:
                eligible_connected_sessions = [
                    session
                    for session in connected_sessions
                    if _normalize_id(session.get("attachment")) == start_plan.get("reuse_attachment")
                ]

            if (
                eligible_connected_sessions
                and start_plan.get("slot_type") == "browser_use"
                and _normalize_id(start_plan.get("runtime_mode")) == "ephemeral"
            ):
                workspace_id = _normalize_id(scope.browser_workspace_id)
                if workspace_id is None:
                    eligible_connected_sessions = []
                else:
                    eligible_connected_sessions = [
                        session
                        for session in eligible_connected_sessions
                        if _normalize_id(session.get("browser_workspace_id")) == workspace_id
                    ]

            reuse_signature = _normalize_id(start_plan.get("reuse_signature"))
            if eligible_connected_sessions and reuse_signature is not None:
                eligible_connected_sessions = [
                    session
                    for session in eligible_connected_sessions
                    if _normalize_id(session.get(BROWSER_USE_EPHEMERAL_REUSE_SIGNATURE_FIELD)) == reuse_signature
                ]
            selected_candidate = _select_discovered_browser_session(
                service=service,
                sessions=eligible_connected_sessions,
                scope=scope,
            )
            if selected_candidate is not None:
                selected_runtime_scope = _runtime_scope_for_resolved_target(scope, selected_candidate)
                browser_session, surface_session = await service.resolve_existing_session(
                    selected_candidate["browser_session_id"],
                    user_id=selected_runtime_scope.user_id,
                    owner_profile_id=selected_runtime_scope.owner_profile_id,
                    bound_ai_id=selected_runtime_scope.bound_ai_id,
                )
                auto_selected_browser_session_id = selected_candidate["browser_session_id"]
            else:
                # IMPORTANT:
                # Implicit start/open without an explicit viewport/session selector must
                # only auto-reuse a connected session. Reusing a pending visible session
                # here makes repeated starts latch onto stale phantom viewports and keeps
                # surfacing "Viewport ... is not connected" instead of provisioning a
                # fresh visible runtime.
                create_kwargs: dict[str, Any] = {
                    "slot_type": start_plan["slot_type"],
                    "_context": _context_with_browser_scope(context, scope),
                }
                if start_plan.get("config"):
                    create_kwargs["config"] = start_plan["config"]
                if start_plan["slot_type"] == "browser_use":
                    # Pre-publication reservation.
                    #
                    # ViewportSessionManager registers and publishes a new
                    # Browser-Use session while ``create_viewport`` is still
                    # awaiting. In that window the runtime is already
                    # discoverable, so a concurrent explicit command could take
                    # its (still free) canonical lane and overtake this open.
                    # Binding after create returns is therefore too late: reserve
                    # the exact runtime id first, claim its lane, and only then
                    # let creation publish it.
                    #
                    # Passing an explicit id skips the manager's own
                    # ``session_id is None`` implicit-reuse loop. That is
                    # equivalent here: this branch is only reached after the
                    # dispatcher's own discovery filtered connected sessions by
                    # the same identity (user/owner/bound AI/workspace/reuse
                    # signature) and found no candidate, and the provisional
                    # workspace lane keeps a concurrent same-workspace open from
                    # running that discovery until this command finishes - so it
                    # observes and reuses this runtime instead of creating a
                    # second one. It also stops a `reuse_connected=False` open
                    # from being silently reused by the manager.
                    reserved_browser_use_session_id = _reserve_implicit_browser_use_session_id()
                    await bind_current_browser_command_runtime(reserved_browser_use_session_id)
                    create_kwargs["session_id"] = reserved_browser_use_session_id
                created = (
                    await create_protected_visible_browser(protected_slot, scope)
                    if protected_slot else await create_viewport(**create_kwargs)
                )
                if not created.get("success"):
                    return _build_browser_runtime_creation_failure(action=normalized_action, created=created)
                auto_created_viewport = _resolve_created_viewport_id(created)
                created_viewport_owned_by_call = _created_viewport_is_owned_by_call(created)
                if start_plan["slot_type"] == CANONICAL_VISIBLE_BROWSER_SLOT_TYPE and protected_slot is None:
                    await _clear_scoped_pending_visible_browser_sessions(
                        service=service,
                        sessions=discovered_sessions,
                        scope=scope,
                        exclude_viewport_id=auto_created_viewport,
                    )
                connection_wait_timeout_ms = _start_connection_timeout_ms(start_plan["slot_type"], timeout_ms)
                try:
                    browser_session, surface_session = await _resolve_started_session(
                        service=service,
                        viewport_id=_require_viewport_id(auto_created_viewport),
                        slot_type=start_plan["slot_type"],
                        scope=scope,
                        timeout_ms=connection_wait_timeout_ms,
                    )
                except Exception:
                    if start_plan["slot_type"] == "browser_use" and created_viewport_owned_by_call:
                        await _cleanup_auto_created_browser_session(
                            service=service,
                            viewport_id=auto_created_viewport,
                            scope=scope,
                            reason="start_resolution_failed",
                        )
                    raise
        else:
            browser_session, surface_session, runtime_scope = await _resolve_browser_target(
                service=service,
                scope=scope,
                viewport_id=viewport_id,
                browser_session_id=browser_session_id,
                surface_session_id=surface_session_id,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
                allow_implicit_session=allow_implicit_session,
            )

        # An implicit open holds only its provisional creation lane until here. Bind
        # the runtime it actually resolved/created so an explicit follow-up on that
        # runtime queues behind this open instead of overtaking it.
        await bind_current_browser_command_runtime(browser_session.browser_session_id)

        explicit_requested_ids = _requested_discovery_ids(
            viewport_id=viewport_id,
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
        )
        _assert_explicit_target_resolved_exactly(
            requested_ids=explicit_requested_ids,
            browser_session=browser_session,
            surface_session=surface_session,
        )

        if runtime_scope is None:
            runtime_scope = _runtime_scope_for_resolved_target(scope, surface_session)

        browser_session_payload = browser_session.to_dict()
        if require_visible_attachment and _normalize_id(browser_session_payload.get("attachment")) != "visible":
            return _build_visible_attachment_requirement_failure(
                action=normalized_action,
                browser_session=browser_session,
                surface_session=surface_session,
            )
        if browser_session_payload.get("is_connected") is False:
            failure_response = _build_connection_failure_response(
                action=normalized_action,
                browser_session=browser_session,
                surface_session=surface_session,
                error=(
                    (
                        "브라우저 기동 시도 중 연결 시간이 초과되었습니다 "
                        f"({connection_wait_timeout_ms}ms): "
                    )
                    if normalized_action in {"start", "open"} and connection_wait_timeout_ms is not None
                    else ""
                )
                + (
                    f"Viewport "
                    f"{_normalize_id(browser_session_payload.get('viewport_id')) or viewport_id or auto_created_viewport or 'unknown'} "
                    "is not connected"
                ),
                viewport_id=viewport_id,
                auto_created_viewport=auto_created_viewport,
                auto_created_viewport_owned=created_viewport_owned_by_call,
            )
            failure_response = await _attach_connection_failure_scope_diagnostics(
                service=service,
                failure_response=failure_response,
                scope=scope,
                session_hint=viewport_id
                or _normalize_id(browser_session_payload.get("viewport_id"))
                or _normalize_id(browser_session_payload.get("browser_session_id")),
                include_scope_diagnostics=include_scope_diagnostics,
            )
            if (
                auto_created_viewport
                and created_viewport_owned_by_call
                and _normalize_id(browser_session_payload.get("attachment")) != "visible"
            ):
                await _cleanup_auto_created_browser_session(
                    service=service,
                    viewport_id=auto_created_viewport,
                    scope=scope,
                    reason="connection_failed",
                )
            if _is_visible_connection_pending_action(normalized_action) and _can_return_visible_connection_pending(
                failure_response
            ):
                return _to_visible_connection_pending_response(failure_response)
            return failure_response

        navigation_payload = None
        if normalized_action in {"start", "open"} and _normalize_id(url):
            try:
                navigation_result = await service.navigate(
                    browser_session.browser_session_id,
                    url,
                    user_id=runtime_scope.user_id,
                    owner_profile_id=runtime_scope.owner_profile_id,
                    bound_ai_id=runtime_scope.bound_ai_id,
                    operator_ai_id=runtime_scope.operator_ai_id,
                    policy=policy,
                    timeout_ms=timeout_ms,
                )
            except Exception:
                if (
                    auto_created_viewport
                    and created_viewport_owned_by_call
                    and _normalize_id(browser_session.to_dict().get("attachment")) != "visible"
                ):
                    await _cleanup_auto_created_browser_session(
                        service=service,
                        viewport_id=auto_created_viewport,
                        scope=scope,
                        reason="navigation_raised",
                    )
                raise
            navigation_payload = navigation_result.to_dict()
            if not navigation_result.success:
                response: dict[str, Any] = {
                    "ok": False,
                    "action": normalized_action,
                    "surface_session": surface_session.to_dict(),
                    "browser_session": browser_session.to_dict(),
                    "navigation_result": navigation_payload,
                    "error": navigation_result.error or f"Failed to open {url}",
                    "error_code": _browser_navigation_failure_code(navigation_payload),
                }
                if auto_created_viewport:
                    response["viewport_id"] = auto_created_viewport
                    response["auto_created_viewport"] = created_viewport_owned_by_call
                if (
                    auto_created_viewport
                    and created_viewport_owned_by_call
                    and _normalize_id(browser_session.to_dict().get("attachment")) != "visible"
                ):
                    await _cleanup_auto_created_browser_session(
                        service=service,
                        viewport_id=auto_created_viewport,
                        scope=scope,
                        reason="navigation_failed",
                    )
                return response

        try:
            live_state = await service.get_state(
                browser_session.browser_session_id,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
                timeout_ms=timeout_ms,
            )
        except Exception:
            if (
                auto_created_viewport
                and created_viewport_owned_by_call
                and _normalize_id(browser_session.to_dict().get("attachment")) != "visible"
            ):
                await _cleanup_auto_created_browser_session(
                    service=service,
                    viewport_id=auto_created_viewport,
                    scope=scope,
                    reason="state_observation_raised",
                )
            raise
        live_state_payload = live_state.to_dict()
        if (
            normalized_action in {"start", "open"}
            and live_state.success
            and _normalize_id(browser_session.to_dict().get("attachment")) == "visible"
            and _normalize_id(browser_session.to_dict().get("runtime_mode")) == "chromium_attached"
        ):
            authority_failure = await _validate_authoritative_visible_browser_session(
                service=service,
                scope=runtime_scope,
                browser_session_id=browser_session.browser_session_id,
                require_latest_eligible=(protected_slot is None and target_session_id is None and not viewport_id),
            )
            if authority_failure is not None:
                authority_failure.update(
                    {
                        "action": normalized_action,
                        "surface_session": surface_session.to_dict(),
                        "browser_session": browser_session.to_dict(),
                        "live_state": live_state_payload,
                    }
                )
                if auto_created_viewport:
                    authority_failure["viewport_id"] = auto_created_viewport
                    authority_failure["auto_created_viewport"] = True
                return authority_failure

        synchronized_browser_session = _synchronize_browser_session_payload(browser_session.to_dict(), live_state_payload)
        primary_navigation_succeeded = bool(navigation_payload is not None and navigation_payload.get("success") is not False)
        response: dict[str, Any] = {
            "ok": primary_navigation_succeeded or live_state.success,
            "action": normalized_action,
            "session_id": browser_session.browser_session_id,
            "browser_session_id": browser_session.browser_session_id,
            "surface_session_id": getattr(surface_session, "surface_session_id", None),
            "viewport_id": _normalize_id(synchronized_browser_session.get("viewport_id")),
            "surface_session": surface_session.to_dict(),
            "browser_session": synchronized_browser_session,
            "live_state": live_state_payload,
        }
        if navigation_payload is not None:
            response["navigation_result"] = navigation_payload
            response["opened_url"] = url
        if auto_selected_browser_session_id:
            response["auto_selected_browser_session_id"] = auto_selected_browser_session_id
        if auto_created_viewport:
            response["viewport_id"] = auto_created_viewport
            response["auto_created_viewport"] = created_viewport_owned_by_call
        if compact:
            top_level_display_snapshot = None
            compact_live_state, live_state_display_snapshot = _compact_action_result_shell(response["live_state"])
            response["live_state"] = compact_live_state
            if isinstance(live_state_display_snapshot, dict):
                top_level_display_snapshot = live_state_display_snapshot
            if "navigation_result" in response and isinstance(response["navigation_result"], dict):
                compact_navigation_result, navigation_display_snapshot = _compact_action_result_shell(
                    response["navigation_result"]
                )
                response["navigation_result"] = compact_navigation_result
                if top_level_display_snapshot is None and isinstance(navigation_display_snapshot, dict):
                    top_level_display_snapshot = navigation_display_snapshot
            response["surface_session"] = _compact_session_shell(response["surface_session"])
            response["browser_session"] = _compact_browser_session_shell(response["browser_session"])
            if top_level_display_snapshot is not None:
                response["display_snapshot"] = top_level_display_snapshot
        if not live_state.success:
            error_text = live_state.error or "Browser viewport is not connected"
            if "not connected" in error_text.lower():
                if normalized_action in {"start", "open"} and connection_wait_timeout_ms is not None:
                    error_text = (
                        "브라우저 기동 시도 중 연결 시간이 초과되었습니다 "
                        f"({connection_wait_timeout_ms}ms): {error_text}"
                    )
                failure_response = _build_connection_failure_response(
                    action=normalized_action,
                    browser_session=browser_session,
                    surface_session=surface_session,
                    error=error_text,
                    viewport_id=viewport_id,
                    auto_created_viewport=auto_created_viewport,
                    auto_created_viewport_owned=created_viewport_owned_by_call,
                )
                failure_response["live_state"] = live_state_payload
                failure_response = await _attach_connection_failure_scope_diagnostics(
                    service=service,
                    failure_response=failure_response,
                    scope=scope,
                    session_hint=viewport_id
                    or _normalize_id(browser_session.to_dict().get("viewport_id"))
                    or _normalize_id(browser_session.browser_session_id),
                    include_scope_diagnostics=include_scope_diagnostics,
                )
                if (
                    auto_created_viewport
                    and created_viewport_owned_by_call
                    and _normalize_id(browser_session.to_dict().get("attachment")) != "visible"
                ):
                    await _cleanup_auto_created_browser_session(
                        service=service,
                        viewport_id=auto_created_viewport,
                        scope=scope,
                        reason="state_connection_failed",
                    )
                if _is_visible_connection_pending_action(normalized_action) and _can_return_visible_connection_pending(
                    failure_response
                ):
                    return _to_visible_connection_pending_response(failure_response)
                return failure_response
            if primary_navigation_succeeded and normalized_action in {"start", "open"}:
                response["state_observation"] = "unavailable"
                response["warning"] = "Navigation succeeded, but post-open state observation did not complete."
            else:
                response["ok"] = False
                response["error"] = error_text
                if (
                    auto_created_viewport
                    and created_viewport_owned_by_call
                    and _normalize_id(browser_session.to_dict().get("attachment")) != "visible"
                ):
                    await _cleanup_auto_created_browser_session(
                        service=service,
                        viewport_id=auto_created_viewport,
                        scope=scope,
                        reason="state_observation_failed",
                    )
            if isinstance(live_state_payload, dict):
                live_state_payload_payload = live_state_payload.get("payload")
                if isinstance(live_state_payload_payload, dict):
                    live_state_error_code = _normalize_id(live_state_payload_payload.get("error_code"))
                    if live_state_error_code:
                        response["error_code"] = live_state_error_code
                        recovery = live_state_payload_payload.get("recovery")
                        if isinstance(recovery, dict):
                            response["recovery"] = recovery
        if normalized_action not in {"start", "open"}:
            return response
        return await _attach_browser_screenshot_evidence(
            service=service,
            response=response,
            browser_session_id=browser_session.browser_session_id,
            scope=runtime_scope,
            policy=policy,
            options=_browser_action_options(params=params, request=request),
            action=normalized_action,
        )

    if normalized_action in {"stop", "close"}:
        target_session_id = _resolve_existing_browser_session_identifier(
            browser_session_id=browser_session_id,
            surface_session_id=surface_session_id,
        ) or viewport_id
        stop_scope = scope
        if target_session_id is None:
            if not allow_implicit_session:
                raise ValueError("session_id is required for stop")
            discovered_sessions = await service.discover_sessions(
                user_id=scope.user_id,
                owner_profile_id=scope.owner_profile_id,
                bound_ai_id=scope.bound_ai_id,
                allow_same_user_session_sharing=False,
            )
            candidate = _select_discovered_browser_session(
                service=service,
                sessions=discovered_sessions,
                scope=scope,
            )
            if candidate is None:
                raise ValueError("session_id is required for stop")
            target_session_id = candidate["browser_session_id"]
        else:
            _browser_session, _surface_session, stop_scope = await _resolve_explicit_browser_session_access(
                service=service,
                scope=scope,
                target_session_id=target_session_id,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
            )
        # An implicit close only learns its runtime here. Bind it before stopping so
        # the teardown queues behind any command still driving that runtime.
        await bind_current_browser_command_runtime(target_session_id)
        closed = bool(
            await service.stop_session(
                target_session_id,
                user_id=stop_scope.user_id,
                owner_profile_id=stop_scope.owner_profile_id,
                bound_ai_id=stop_scope.bound_ai_id,
            )
        )
        return {
            "ok": bool(closed),
            "action": normalized_action,
            "closed": bool(closed),
            "session_id": target_session_id,
            "runtime_disposition": "managed_browser_session_stopped",
            "visible_surface_closed": False,
        }

    if normalized_action == "grid_snapshot":
        grid_params = dict(params or {})
        grid_limit = resolve_browser_result_limit_from_sources(
            limit,
            grid_params,
            default=BROWSER_DEFAULT_GRID_LIMIT,
        )
        result = await service.grid_snapshot(
            user_id=scope.user_id,
            owner_profile_id=scope.owner_profile_id,
            bound_ai_id=scope.bound_ai_id,
            limit=grid_limit,
            include_inline_preview=bool(grid_params.get("include_inline_preview")),
            policy=policy,
        )
        return {"ok": True, "action": normalized_action, **result}

    browser_session, surface_session, runtime_scope = await _resolve_browser_target(
        service=service,
        scope=scope,
        viewport_id=viewport_id,
        browser_session_id=browser_session_id,
        surface_session_id=surface_session_id,
        allow_same_user_session_sharing=allow_same_user_session_sharing,
        allow_implicit_session=allow_implicit_session,
    )
    target_browser_session_id = browser_session.browser_session_id
    await bind_current_browser_command_runtime(target_browser_session_id)

    browser_session_payload = browser_session.to_dict()
    if require_visible_attachment and _normalize_id(browser_session_payload.get("attachment")) != "visible":
        return _build_visible_attachment_requirement_failure(
            action=normalized_action,
            browser_session=browser_session,
            surface_session=surface_session,
        )
    if browser_session_payload.get("is_connected") is False:
        failure_response = _build_connection_failure_response(
            action=normalized_action,
            browser_session=browser_session,
            surface_session=surface_session,
            viewport_id=viewport_id,
            error=f"Viewport {_normalize_id(browser_session_payload.get('viewport_id')) or viewport_id or 'unknown'} is not connected",
        )
        return await _attach_connection_failure_scope_diagnostics(
            service=service,
            failure_response=failure_response,
            scope=scope,
            session_hint=viewport_id
            or _normalize_id(browser_session.to_dict().get("viewport_id"))
            or _normalize_id(browser_session.browser_session_id),
            include_scope_diagnostics=include_scope_diagnostics,
        )


    asset_response = await dispatch_browser_asset_action(
        service=service,
        action=normalized_action,
        target_browser_session_id=target_browser_session_id,
        runtime_scope=runtime_scope,
        caller_scope=scope,
        context=context,
        policy=policy,
        request=request,
        params=params,
        kind=kind,
        ref=ref,
        target=target,
        selector=selector,
        button=button,
        coordinate_space=coordinate_space,
        basis_frame_id=basis_frame_id,
        x=x,
        y=y,
        text=text,
        max_chars=max_chars,
        timeout_ms=timeout_ms,
        browser_action_options=_browser_action_options,
        context_with_browser_scope=_context_with_browser_scope,
        attach_screenshot_evidence=_attach_browser_screenshot_evidence,
        start_background_operation=_start_browser_background_operation,
        build_background_start_ack=_build_browser_background_start_ack,
        download_ref_recovery=_browser_download_ref_recovery,
    )
    if asset_response is not None:
        return asset_response


    if normalized_action == "network":
        normalized_network_kind = _normalize_id(kind or (request or {}).get("kind") or (params or {}).get("kind")) or "list"
        result = await service.manage_network(
            target_browser_session_id,
            normalized_network_kind,
            params or {},
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            policy=policy,
            **await _explicit_target_kwargs(
                params, service=service, scope=runtime_scope, browser_session_id=target_browser_session_id, policy=policy,
            ),
        )
        return {
            "ok": result.get("success") is not False and result.get("error") is None,
            "action": normalized_action,
            "kind": normalized_network_kind,
            "result": result,
            "external_content": {**_browser_external_content("network"), "wrapped": False},
        }

    if normalized_action == "storage":
        storage_params = dict(params or {})
        storage_key = _storage_data_key(storage_params.get("storage_key"))
        if storage_key is not None and "key" not in storage_params:
            storage_params["key"] = storage_key
        if key is not None and "key" not in storage_params:
            storage_params["key"] = key
        if "value" not in storage_params and "value" in locals() and value is not None:
            storage_params["value"] = value
        if text is not None and "value" not in storage_params:
            storage_params["value"] = text
        normalized_storage_kind = _normalize_id(kind or (request or {}).get("kind") or storage_params.get("kind")) or "get"
        if normalized_storage_kind == "set" and ("value" not in storage_params or storage_params.get("value") is None):
            raise ValueError("value is required for storage kind=set. Use an empty string when the intended value is empty.")
        storage_params = _normalize_cookie_storage_params(storage_params, kind=normalized_storage_kind)
        result = await service.manage_storage(
            target_browser_session_id,
            normalized_storage_kind,
            storage_params,
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            policy=policy,
        )
        origin_failure = _storage_origin_unavailable_response(
            action=normalized_action,
            kind=normalized_storage_kind,
            result=result,
        )
        if origin_failure is not None:
            return origin_failure
        return {"ok": result.get("success") is not False, "action": normalized_action, "kind": normalized_storage_kind, "result": result}

    if normalized_action == "record":
        recording_kind = _normalize_id(kind or (request or {}).get("kind") or (params or {}).get("kind")) or "trace"
        result = await service.manage_recording(
            target_browser_session_id,
            recording_kind,
            params or {},
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            policy=policy,
        )
        return {
            "ok": result.get("success") is not False and result.get("error") is None,
            "action": normalized_action,
            "kind": recording_kind,
            "result": result,
        }

    if normalized_action == "tabs":
        tabs = await service.list_tabs(
            target_browser_session_id,
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            policy=policy,
        )
        tabs_payload = [tab.to_dict() for tab in tabs]
        response = {
            "ok": True,
            "action": normalized_action,
            "tabs": tabs_payload,
            "external_content": _browser_external_content("tabs"),
        }
        content_text = _wrap_browser_untrusted_content(kind="tabs", text=_tabs_content_text(tabs_payload))
        if content_text is not None:
            response["content_text"] = content_text
        return response

    if normalized_action == "command":
        normalized_command = _normalize_id(command)
        if normalized_command is None:
            raise ValueError("command is required for action=command")
        if normalized_command in {"state", "get_state"}:
            state_result = await service.get_state(
                target_browser_session_id,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
            )
            return {
                "ok": state_result.success,
                "action": normalized_action,
                "command": normalized_command,
                "result": state_result.to_dict(),
            }
        result = await service.execute_native_command(
            target_browser_session_id,
            normalized_command,
            command_params or {},
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            policy=policy,
        )
        return {
            "ok": _native_command_succeeded(result),
            "action": normalized_action,
            "command": normalized_command,
            "result": result,
        }

    if normalized_action == "snapshot":
        # Public browser schema keeps snapshot format implicit.  Non-ai values
        # are accepted as legacy/no-op compatibility instead of keeping a
        # single-value public field in the flat callable surface.
        normalized_refs_mode = _normalize_id(refs_mode) or "role"
        if normalized_refs_mode not in {"role", "semantic"}:
            raise ValueError("Current KAIT browser snapshot supports refs_mode='role' or refs_mode='semantic'")
        snapshot_max_chars = resolve_browser_text_max_chars(
            max_chars,
            default=BROWSER_DEFAULT_TEXT_MAX_CHARS,
        )
        root_ref = _normalize_id(ref)
        try:
            snapshot = await service.snapshot(
                target_browser_session_id,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
                options=BrowserSnapshotOptions(
                    interactive=interactive,
                    compact=compact,
                    depth=depth,
                    max_chars=snapshot_max_chars,
                    refs_mode=BrowserRefsMode(normalized_refs_mode),
                ),
                **({"root_ref": root_ref} if root_ref is not None else {}),
                **await _explicit_target_kwargs(
                    params, service=service, scope=runtime_scope, browser_session_id=target_browser_session_id, policy=policy,
                ),
            )
        except BrowserTargetResolutionError as error:
            if root_ref is None:
                raise
            return {
                "ok": False,
                "action": normalized_action,
                "error": str(error),
                "error_code": getattr(error, "error_code", "browser_target_resolution_failed"),
                "recovery": {
                    "next_action": "snapshot",
                    "safe_retry": True,
                    "hint": "Take a full snapshot (without ref), then retry the subtree snapshot with a current ref.",
                },
            }
        snapshot_payload = snapshot.to_dict()
        response = {
            "ok": True,
            "action": normalized_action,
            "snapshot": snapshot_payload,
            "external_content": _browser_external_content("snapshot"),
        }
        content_text = _wrap_browser_untrusted_content(kind="snapshot", text=snapshot_payload.get("snapshot"))
        if content_text is not None:
            response["content_text"] = content_text
        return await _attach_browser_screenshot_evidence(
            service=service,
            response=response,
            browser_session_id=target_browser_session_id,
            scope=runtime_scope,
            policy=policy,
            options=_browser_action_options(params=params, request=request),
            action=normalized_action,
            target=_background_target_kwargs(params),
        )

    if normalized_action == "extract":
        normalized_extract_kind = _normalize_id(kind or (request or {}).get("kind"))
        if normalized_extract_kind is None:
            raise ValueError(
                "kind is required for extract. Example: action='extract', kind='visible_media'"
            )
        extract_limit = resolve_browser_result_limit_from_sources(
            limit,
            params,
            default=BROWSER_DEFAULT_EXTRACT_LIMIT,
        )
        extract_max_chars = resolve_browser_text_max_chars_from_sources(
            max_chars,
            params,
            default=BROWSER_DEFAULT_TEXT_MAX_CHARS,
        )
        async def _run_browser_extract_action() -> dict[str, Any]:
            result = await service.extract(
                target_browser_session_id,
                BrowserExtractKind(normalized_extract_kind),
                limit=extract_limit,
                max_chars=extract_max_chars,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
                **await _explicit_target_kwargs(
                    params, service=service, scope=runtime_scope, browser_session_id=target_browser_session_id, policy=policy,
                ),
            )
            external_content = _browser_external_content("extract")
            if isinstance(result, dict):
                result = {**result, "external_content": external_content}
            response = {
                "ok": True,
                "action": normalized_action,
                "kind": normalized_extract_kind,
                "result": result,
                "external_content": external_content,
            }
            content_text = _wrap_browser_untrusted_content(
                kind="extract",
                text=_extract_browser_result_text(result),
            )
            if content_text is not None:
                response["content_text"] = content_text
            return await _attach_browser_screenshot_evidence(
                service=service,
                response=response,
                browser_session_id=target_browser_session_id,
                scope=runtime_scope,
                policy=policy,
                options=_browser_action_options(params=params, request=request),
                action=normalized_action,
                target=_background_target_kwargs(params),
            )

        if extract_max_chars >= _BROWSER_LONG_EXTRACT_MAX_CHARS:
            operation = _start_browser_background_operation(
                action=normalized_action,
                session_id=target_browser_session_id,
                scope=scope,
                context=context,
                run_coro_factory=_run_browser_extract_action,
            )
            if operation.get("ok") is False:
                return operation
            return _build_browser_background_start_ack(
                action=normalized_action,
                operation_id=str(operation["operation_id"]),
                session_id=target_browser_session_id,
            )

        return await _run_browser_extract_action()

    if normalized_action == "navigate":
        if not url:
            raise ValueError("url is required for navigate")
        result = await service.navigate(
            target_browser_session_id,
            url,
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            operator_ai_id=runtime_scope.operator_ai_id,
            policy=policy,
            timeout_ms=timeout_ms,
            **await _explicit_target_kwargs(
                params, service=service, scope=runtime_scope, browser_session_id=target_browser_session_id, policy=policy,
            ),
        )
        result_payload = result.to_dict()
        response = {"ok": result.success, "action": normalized_action, "result": result_payload}
        if not result.success:
            response["error"] = result.error or f"Failed to navigate to {url}"
            response["error_code"] = _browser_navigation_failure_code(result_payload)
        return await _attach_browser_screenshot_evidence(
            service=service,
            response=response,
            browser_session_id=target_browser_session_id,
            scope=runtime_scope,
            policy=policy,
            options=_browser_action_options(params=params, request=request),
            action=normalized_action,
            target=_background_target_kwargs(params),
        )

    if normalized_action == "screenshot":
        screenshot_params = dict(params or {})
        if browser_element_screenshot_requested(ref=ref, selector=selector, target=target):
            if screenshot_params.get("clip") is not None:
                raise ValueError(
                    "screenshot takes clip (a viewport box) or ref/selector/target (one element), not both"
                )
            element_request = build_browser_action_request(
                request=None, kind="scrollIntoView", ref=ref, target=target, url=None,
                x=None, y=None, coordinate_space=None, basis_frame_id=None, button=None,
                text=None, key=None, value=None, values=None, fields=None, modifiers=None,
                delta_x=None, delta_y=None, time_ms=None, selector=selector, text_gone=None,
                timeout_ms=timeout_ms, fn=None, script=None, repeat=None, hold_ms=None,
                params={
                    key: value for key, value in screenshot_params.items()
                    if key in {"target_id", "targetId", "target_generation", "targetGeneration"}
                },
                include_screenshot=False,
            )
            await _admit_requested_target(
                service=service,
                scope=runtime_scope,
                browser_session_id=target_browser_session_id,
                requested_target_id=_target_id_from_payloads(request=request, params=screenshot_params),
                target_generation=element_request.target_generation,
                policy=policy,
            )
            identity = {
                "user_id": runtime_scope.user_id,
                "owner_profile_id": runtime_scope.owner_profile_id,
                "bound_ai_id": runtime_scope.bound_ai_id,
                "operator_ai_id": runtime_scope.operator_ai_id,
                "policy": policy,
            }
            # One re-aim, like the pointer path: capture, then prove the element
            # is still where it was. A second disagreement is a moving page, not
            # a retry-able hiccup.
            retried = False
            while True:
                before = await service.execute_action(target_browser_session_id, element_request, **identity)
                rect_before = _element_rect_from_action_result(before.to_dict())
                if rect_before is None:
                    # A second pass only happens after a first one scrolled and captured.
                    return element_screenshot_unresolved_response(
                        normalized_action, before.to_dict(), already_moved=retried,
                    )
                result = await service.screenshot(
                    target_browser_session_id,
                    timeout_ms=timeout_ms,
                    params={**screenshot_params, "element_clip": rect_before},
                    **identity,
                )
                if not result.success:
                    # No pixels were produced, so there is nothing to verify. Scrolling
                    # again would only re-enter the failure and could replace the real
                    # capture error with browser_target_moved.
                    break
                after = await service.execute_action(target_browser_session_id, element_request, **identity)
                rect_after = _element_rect_from_action_result(after.to_dict())
                if not _element_rect_moved(rect_before, rect_after):
                    break
                if retried:
                    return element_screenshot_moved_response(
                        normalized_action, before=rect_before, after=rect_after
                    )
                retried = True
        else:
            result = await service.screenshot(
                target_browser_session_id,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
                timeout_ms=timeout_ms,
                params=screenshot_params,
            )
        stripped_result = _strip_inline_screenshot_payload(result.to_dict())
        model_content_parts = _collect_browser_model_content_parts(stripped_result)
        coordinate_frame = _collect_browser_coordinate_frame(stripped_result)
        element_capture = _collect_browser_element_capture(stripped_result)
        result_payload, output_segments = _promote_browser_output_segments(stripped_result)
        result_payload = _strip_browser_model_content_parts(result_payload)
        canonical_diagnostics = None
        if not result.success:
            payload = result_payload.get("payload") if isinstance(result_payload, dict) else None
            if isinstance(payload, dict) and isinstance(payload.get("diagnostics"), dict):
                canonical_diagnostics = payload.pop("diagnostics")
            elif isinstance(result_payload, dict) and isinstance(result_payload.get("diagnostics"), dict):
                canonical_diagnostics = result_payload.pop("diagnostics")
        response = {
            "ok": result.success,
            "action": normalized_action,
            "summary": _screenshot_summary(result.success, result_payload),
            "result": result_payload,
        }
        repeated_frame = _repeated_frame_fact(result_payload)
        if repeated_frame is not None:
            # The annotation alone is not enough: this response is rendered from
            # summary/coordinate hints, so a fact left only inside `result` is
            # never read. Measured 2026-12-07: two captures with an identical
            # pixel digest produced no visible warning, and the unchanged frame
            # was read as "still working". Surface it where the reader looks.
            response["repeated_frame"] = True
            response["frame_freshness"] = "repeated"
            response["frame_freshness_note"] = repeated_frame
        if canonical_diagnostics is not None:
            response["diagnostics"] = canonical_diagnostics
        if coordinate_frame is not None:
            # How to turn a pixel in the attached image back into a click.
            response["coordinate_frame"] = coordinate_frame
        if element_capture is not None:
            # An element bigger than the viewport is captured in part, so the
            # image is not the whole control: the model is told, not left to
            # assume the picture is the element.
            response["element"] = element_capture
        _append_browser_model_content(response, model_content_parts)
        if output_segments:
            response["output_segments"] = output_segments
        return response

    if normalized_action == "overview":
        overview_params = dict(params or {})
        result = await service.overview(
            target_browser_session_id,
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            operator_ai_id=runtime_scope.operator_ai_id,
            policy=policy,
            timeout_ms=timeout_ms,
            params=overview_params,
        )
        stripped_result = _strip_inline_screenshot_payload(result.to_dict())
        model_content_parts = _collect_browser_model_content_parts(stripped_result)
        result_payload, output_segments = _promote_browser_output_segments(stripped_result)
        result_payload = _strip_browser_model_content_parts(result_payload)
        result_payload = _strip_browser_overview_nested_output_segments(result_payload)
        response = {
            "ok": result.success,
            "action": normalized_action,
            "summary": "Browser page overview captured." if result.success else "Browser page overview capture failed.",
            "result": result_payload,
        }
        _append_browser_model_content(response, model_content_parts)
        if output_segments:
            response["output_segments"] = output_segments
        if not result.success:
            response["error"] = result.error or "Browser page overview capture failed."
            payload = result_payload.get("payload") if isinstance(result_payload, dict) else None
            if isinstance(payload, dict) and _normalize_id(payload.get("error_code")):
                response["error_code"] = payload["error_code"]
        return response

    if normalized_action == "get_state":
        result = await service.get_state(
            target_browser_session_id,
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            operator_ai_id=runtime_scope.operator_ai_id,
            policy=policy,
            timeout_ms=timeout_ms,
            **await _explicit_target_kwargs(
                params, service=service, scope=runtime_scope, browser_session_id=target_browser_session_id, policy=policy,
            ),
        )
        response = {"ok": result.success, "action": normalized_action, "result": result.to_dict()}
        return await _attach_browser_screenshot_evidence(
            service=service,
            response=response,
            browser_session_id=target_browser_session_id,
            scope=runtime_scope,
            policy=policy,
            options=_browser_action_options(params=params, request=request),
            action=normalized_action,
            target=_background_target_kwargs(params),
        )

    if normalized_action == "sequence":
        response = await _execute_browser_action_sequence(
            service=service,
            browser_session_id=target_browser_session_id,
            scope=runtime_scope,
            policy=policy,
            request=request,
            params=params,
        )
        return await _attach_browser_screenshot_evidence(
            service=service,
            response=response,
            browser_session_id=target_browser_session_id,
            scope=runtime_scope,
            policy=policy,
            options=_browser_action_options(params=params, request=request),
            action=normalized_action,
        )

    if normalized_action == "act":
        built_request = build_browser_action_request(
            request=request,
            kind=kind,
            ref=ref,
            target=target,
            url=url,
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
            params=params,
            include_screenshot=include_screenshot,
        )
        requested_target_id = _target_id_from_payloads(request=request, params=params)
        if built_request.kind not in {BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}:
            await _admit_requested_target(
                service=service,
                scope=runtime_scope,
                browser_session_id=target_browser_session_id,
                requested_target_id=requested_target_id,
                target_generation=built_request.target_generation,
                policy=policy,
            )
        result = await service.execute_action(
            target_browser_session_id,
            built_request,
            user_id=runtime_scope.user_id,
            owner_profile_id=runtime_scope.owner_profile_id,
            bound_ai_id=runtime_scope.bound_ai_id,
            operator_ai_id=runtime_scope.operator_ai_id,
            policy=policy,
        )
        result_payload = _strip_inline_screenshot_payload(result.to_dict())
        response: dict[str, Any] = {
            "ok": result.success,
            "action": normalized_action,
            "request": built_request.to_dict(),
            "result": result_payload,
        }
        if compact:
            compact_result_payload, display_snapshot = _compact_action_result_shell(result_payload)
            response["result"] = compact_result_payload
            if isinstance(display_snapshot, dict):
                response["display_snapshot"] = display_snapshot
        if built_request.kind.value in {"find", "console"}:
            # Bounded diagnostic data is not screenshot/metadata material. Do not
            # recursively promote page-authored output_segments or remove keys.
            response["result"] = result.to_dict()
            response["external_content"] = {**_browser_external_content(built_request.kind.value), "wrapped": False}
            return response
        promoted_result_payload, output_segments = _promote_browser_output_segments(response["result"])
        response["result"] = promoted_result_payload
        if output_segments:
            response["output_segments"] = output_segments
        return await _attach_browser_screenshot_evidence(
            service=service,
            response=response,
            browser_session_id=target_browser_session_id,
            scope=runtime_scope,
            policy=policy,
            options=built_request.options,
            action=normalized_action,
            target=_background_target_kwargs(params),
        )

    raise ValueError(f"Unsupported browser action: {normalized_action}")
