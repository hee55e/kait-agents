from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, TypeAlias

from kait_os_main.contracts.browser import (
    BrowserPolicyContract,
    resolve_browser_download_timeout_ms,
    resolve_browser_text_max_chars_from_params,
)

from .context import BrowserToolScope
from .response_compaction import _normalize_id

if TYPE_CHECKING:
    from kait_os_main.services.browser.authority import BrowserAuthorityService


_BROWSER_LONG_DOWNLOAD_TIMEOUT_MS = 120_000
BrowserPayload: TypeAlias = dict[str, object]


async def dispatch_browser_asset_action(
    *,
    service: BrowserAuthorityService,
    action: str,
    target_browser_session_id: str,
    runtime_scope: BrowserToolScope,
    caller_scope: BrowserToolScope,
    context: BrowserPayload | None,
    policy: BrowserPolicyContract,
    request: BrowserPayload | None,
    params: BrowserPayload | None,
    kind: str | None,
    ref: str | None,
    target: BrowserPayload | None,
    selector: str | None,
    button: str | None,
    coordinate_space: str | None,
    basis_frame_id: str | None,
    x: int | None,
    y: int | None,
    text: str | None,
    max_chars: int | None,
    timeout_ms: int | None,
    browser_action_options: Callable[..., BrowserPayload],
    context_with_browser_scope: Callable[[BrowserPayload | None, BrowserToolScope], BrowserPayload],
    attach_screenshot_evidence: Callable[..., Awaitable[BrowserPayload]],
    start_background_operation: Callable[..., BrowserPayload],
    build_background_start_ack: Callable[..., BrowserPayload],
    download_ref_recovery: Callable[..., BrowserPayload],
) -> BrowserPayload | None:
    """Execute admitted download/asset actions without re-resolving authority."""

    if action == "download":
        capture_params: BrowserPayload = {}
        if isinstance(request, dict):
            capture_params.update(request)
        if isinstance(params, dict):
            capture_params.update(params)
        if (x is not None or y is not None) and not isinstance(capture_params.get("point"), dict):
            capture_params["point"] = {"x": x, "y": y}
        if ref is not None and not isinstance(capture_params.get("point"), dict):
            capture_params["ref"] = ref
        if not isinstance(capture_params.get("target"), dict):
            if isinstance(target, dict):
                capture_params["target"] = dict(target)
            elif selector:
                capture_params["target"] = {"selector": selector}
        if button is not None and "button" not in capture_params:
            capture_params["button"] = button
        if (
            coordinate_space is not None
            and "coordinate_space" not in capture_params
            and "coordinateSpace" not in capture_params
            and "inputCoordinateSpace" not in capture_params
            and "input_coordinate_space" not in capture_params
        ):
            capture_params["coordinate_space"] = coordinate_space
        if basis_frame_id is not None and "basis_frame_id" not in capture_params and "basisFrameId" not in capture_params:
            capture_params["basis_frame_id"] = basis_frame_id
        if timeout_ms is not None and "download_timeout_ms" not in capture_params:
            capture_params["download_timeout_ms"] = timeout_ms
        capture_params.setdefault("prefer_direct_download_url", True)
        resolved_download_timeout_ms = resolve_browser_download_timeout_ms(capture_params)

        async def _run_browser_download_action() -> BrowserPayload:
            result = await service.capture_asset(
                target_browser_session_id,
                "click_and_collect_download",
                capture_params,
                user_id=runtime_scope.user_id,
                owner_profile_id=runtime_scope.owner_profile_id,
                bound_ai_id=runtime_scope.bound_ai_id,
                operator_ai_id=runtime_scope.operator_ai_id,
                policy=policy,
                context=context_with_browser_scope(context, runtime_scope),
            )
            ok = result.get("success") is not False and result.get("ok") is not False
            response = dict(result)
            recovery_payload = response.get("recovery")
            runtime_decided = isinstance(recovery_payload, dict) and (
                recovery_payload.get("safe_retry") is False
                or response.get("download_started") is True
                or response.get("error_code") == "browser_download_unsupported_runtime"
            )
            # A click that already reached the page (or a runtime that cannot collect the
            # file at all) must not be dressed up as "take a fresh ref and try again".
            if not ok and ref is not None and isinstance(recovery_payload, dict) and not runtime_decided:
                recovery = dict(response["recovery"])
                recovery.setdefault("next_action", "browser.snapshot_then_download")
                recovery.setdefault("retry_sequence", ["browser.snapshot", "browser.download"])
                recovery.setdefault("refresh_ref_before_retry", True)
                recovery.setdefault("stale_or_missing_ref", ref)
                recovery.setdefault("reason", "download_failed_after_ref_resolution")
                if "snapshot" not in str(recovery.get("hint") or ""):
                    recovery["hint"] = download_ref_recovery(
                        ref,
                        reason=str(recovery.get("reason")),
                    )["hint"]
                response["recovery"] = recovery
            response["ok"] = bool(ok)
            response["action"] = action
            response["kind"] = "click_and_collect_download"
            return await attach_screenshot_evidence(
                service=service,
                response=response,
                browser_session_id=target_browser_session_id,
                scope=runtime_scope,
                policy=policy,
                options=browser_action_options(params=params, request=request),
                action=action,
            )

        if resolved_download_timeout_ms >= _BROWSER_LONG_DOWNLOAD_TIMEOUT_MS:
            operation = start_background_operation(
                action=action,
                session_id=target_browser_session_id,
                scope=caller_scope,
                context=context,
                run_coro_factory=_run_browser_download_action,
            )
            if operation.get("ok") is False:
                return operation
            return build_background_start_ack(
                action=action,
                operation_id=str(operation["operation_id"]),
                session_id=target_browser_session_id,
            )
        return await _run_browser_download_action()

    if action != "asset_capture":
        return None

    capture_params = {}
    if isinstance(request, dict):
        capture_params.update(request)
    if isinstance(params, dict):
        capture_params.update(params)
    if text is not None and "text" not in capture_params:
        capture_params["text"] = text
    if max_chars is not None and "max_chars" not in capture_params and "max_text_chars" not in capture_params:
        capture_params["max_chars"] = max_chars
    if (x is not None or y is not None) and not isinstance(capture_params.get("point"), dict):
        capture_params["point"] = {"x": x, "y": y}
    if (
        coordinate_space is not None
        and "coordinate_space" not in capture_params
        and "coordinateSpace" not in capture_params
        and "inputCoordinateSpace" not in capture_params
        and "input_coordinate_space" not in capture_params
    ):
        capture_params["coordinate_space"] = coordinate_space
    if timeout_ms is not None and "download_timeout_ms" not in capture_params:
        capture_params["download_timeout_ms"] = timeout_ms
    request_kind = request.get("kind") if isinstance(request, dict) else None
    capture_kind = _normalize_id(kind or request_kind or capture_params.get("kind"))
    if capture_kind is None:
        capture_kind = "capture_region" if isinstance(capture_params.get("region"), dict) else "save_at_point"
    if capture_kind == "click_and_collect_download":
        resolve_browser_download_timeout_ms(capture_params)
    if capture_kind == "select_copy_to_asset":
        resolve_browser_text_max_chars_from_params(capture_params)
    result = await service.capture_asset(
        target_browser_session_id,
        capture_kind,
        capture_params,
        user_id=runtime_scope.user_id,
        owner_profile_id=runtime_scope.owner_profile_id,
        bound_ai_id=runtime_scope.bound_ai_id,
        operator_ai_id=runtime_scope.operator_ai_id,
        policy=policy,
        context=context_with_browser_scope(context, runtime_scope),
    )
    ok = result.get("success") is not False and result.get("ok") is not False
    response = dict(result)
    response["ok"] = bool(ok)
    response["action"] = action
    response["kind"] = str(response.get("kind") or capture_kind)
    return await attach_screenshot_evidence(
        service=service,
        response=response,
        browser_session_id=target_browser_session_id,
        scope=runtime_scope,
        policy=policy,
        options=browser_action_options(params=params, request=request),
        action=action,
    )


__all__ = ["dispatch_browser_asset_action"]
