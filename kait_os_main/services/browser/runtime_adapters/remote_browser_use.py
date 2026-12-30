from __future__ import annotations

from dataclasses import replace
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from kait_os_main.contracts.browser import (
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionResult,
    BrowserExtractKind,
    BrowserPolicyContract,
    BrowserProfileStrategy,
    BrowserRuntimeMode,
    BrowserSessionCapabilities,
    BrowserSessionContract,
    BrowserSnapshotContract,
    BrowserSnapshotOptions,
    BrowserTabContract,
    BrowserTransport,
    SurfaceAttachmentMode,
    SurfaceKind,
    SurfaceSessionContract,
    SurfaceSessionStatus,
)
from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus
from kait_os_main.core.viewport.manager import RemoteViewportSession
from kait_os_main.services.browser.evaluate_script import (
    BrowserEvaluateTransportReply,
    execute_browser_evaluate_plan,
    plan_browser_evaluate_request,
    remote_evaluate_reply_is_compile_failure,
)
from kait_os_main.services.browser.runtime_state import get_browser_runtime_state_store
from kait_os_main.services.browser.screenshot_freshness import (
    annotate_repeated_screenshot_frame,
)

from .base import BrowserRuntimeAdapter


def _normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _operator_context_kwargs(operator_ai_id: str | None) -> dict[str, str]:
    normalized = _normalize_text(operator_ai_id)
    return {"operator_ai_id": normalized} if normalized is not None else {}


_PRINTABLE_KEY_EDITABLE_VALUE_ERROR = "Printable key input did not produce the expected editable value"

def _build_remote_browser_use_evaluate_execution_request(
    request: BrowserActionRequest,
    *,
    script: str | None = None,
) -> BrowserActionRequest:
    """Compile public evaluate semantics before crossing an exact-owner boundary.

    The remote owner still owns policy, session admission, CDP execution, timeout,
    and side effects. Sending the completed wrapper as internal ``execute`` avoids
    asking a long-running owner process to classify the original source with a
    potentially stale evaluate helper.  ``script`` is one wrapped script of the
    local plan (primary or its single untransformed retry).
    """

    if request.kind is not BrowserActionKind.EVALUATE:
        return request
    if script is None:
        script = plan_browser_evaluate_request(request).script
    return replace(request, kind=BrowserActionKind.EXECUTE, fn=None, script=script)


def _normalize_legacy_noneditable_printable_key_result(
    request: BrowserActionRequest,
    *,
    success: bool,
    payload: dict[str, Any],
    error: str | None,
) -> tuple[bool, dict[str, Any], str | None]:
    """Drop one stale owner false-negative without weakening editable verification.

    Older Browser-Use viewport owners treated ``HTMLButtonElement.value`` as an
    editable text value. CDP still dispatched the printable key successfully, but
    the owner returned a failed text-value comparison. Only normalize that exact
    legacy envelope for controls whose tag/role is intrinsically non-text-editable.
    Inputs and textboxes remain strict because their expected/actual value mismatch
    is meaningful evidence of failed text entry.
    """

    requested_key = request.key or request.text or ""
    if (
        success
        or request.kind not in {BrowserActionKind.KEY, BrowserActionKind.PRESS}
        or len(requested_key) != 1
        or not requested_key.isprintable()
        or error != _PRINTABLE_KEY_EDITABLE_VALUE_ERROR
        or payload.get("execution_mode") != "cdp_printable_key"
    ):
        return success, payload, error

    focus = payload.get("pre_key_focus")
    verification = payload.get("text_verification")
    if not isinstance(focus, dict) or not isinstance(verification, dict):
        return success, payload, error
    if verification.get("verified") is not False:
        return success, payload, error

    active_tag = str(focus.get("active_tag") or "").strip().lower()
    active_role = str(focus.get("active_role") or "").strip().lower()
    intrinsically_noneditable = active_tag in {"button", "a", "select", "option"} or (
        active_tag not in {"input", "textarea"}
        and active_role in {"button", "link", "checkbox", "radio"}
    )
    if not intrinsically_noneditable:
        return success, payload, error

    normalized_payload = dict(payload)
    normalized_focus = dict(focus)
    normalized_focus["active_editable"] = False
    normalized_verification = dict(verification)
    normalized_verification.update({"applicable": False, "expected": None, "verified": None})
    normalized_payload["pre_key_focus"] = normalized_focus
    normalized_payload["text_verification"] = normalized_verification
    return True, normalized_payload, None


_ASSET_OPERATION_CONTEXT_ID_KEYS = (
    "user_id",
    "owner_user_id",
    "current_user_id",
    "account_id",
    "ai_instance_id",
    "current_ai_id",
    "owner_ai_instance_id",
    "created_by_ai_instance_id",
    "owner_profile_id",
    "owner_id",
    "bound_ai_id",
    "semantic_owner_id",
    "operator_ai_id",
    "session_id",
    "execution_id",
    "current_execution_id",
    "source_execution_id",
    "trace_id",
    "request_id",
    "tool_call_id",
)


def _asset_operation_context(context: dict[str, Any] | None) -> dict[str, str]:
    """Project caller context onto the JSON-safe identity fields the owner needs.

    Native tool context also carries process-local objects such as DB sessions,
    unit-of-work handles, user models, and callbacks. Those must never cross the
    viewport-owner HTTP boundary.
    """
    if not isinstance(context, dict):
        return {}
    projected: dict[str, str] = {}
    for key in _ASSET_OPERATION_CONTEXT_ID_KEYS:
        value = context.get(key)
        if not isinstance(value, (str, int, UUID)) or isinstance(value, bool):
            continue
        normalized = str(value).strip()
        if normalized:
            projected[key] = normalized
    return projected


def _map_status(status: ViewportSessionStatus) -> SurfaceSessionStatus:
    try:
        return SurfaceSessionStatus(status.value)
    except ValueError:
        return SurfaceSessionStatus.ERROR


def _runtime_mode(session: RemoteViewportSession) -> BrowserRuntimeMode:
    config = dict(getattr(session, "config", {}) or {})
    if config.get("use_cloud"):
        return BrowserRuntimeMode.REMOTE_CDP
    if _normalize_text(config.get("cdp_url")):
        return BrowserRuntimeMode.EXISTING_SESSION
    if _normalize_text(config.get("profile")):
        return BrowserRuntimeMode.MANAGED_PERSISTENT
    return BrowserRuntimeMode.EPHEMERAL


def _profile_strategy(session: RemoteViewportSession) -> BrowserProfileStrategy:
    mode = _runtime_mode(session)
    if mode is BrowserRuntimeMode.EXISTING_SESSION:
        return BrowserProfileStrategy.USER_REUSE
    if mode is BrowserRuntimeMode.MANAGED_PERSISTENT:
        return BrowserProfileStrategy.MANAGED_PERSISTENT
    return BrowserProfileStrategy.EPHEMERAL


def _request_params(request: BrowserActionRequest) -> dict[str, Any]:
    payload = request.to_dict()
    payload.pop("kind", None)
    nested = payload.pop("params", None)
    params = dict(nested) if isinstance(nested, dict) else {}
    params.update(payload)
    return params


_REMOTE_READ_TARGET: ContextVar[tuple[BaseViewportSession, str, int] | None] = ContextVar(
    "remote_browser_read_target", default=None,
)


class _RemoteReadTargetScope:
    @asynccontextmanager
    async def explicit_target_scope(self, session, target_id, target_generation, policy):
        del policy
        if target_id is None:
            yield
            return
        if target_generation is None:
            from kait_os_main.services.browser.interaction import BrowserTargetGenerationRequiredError
            raise BrowserTargetGenerationRequiredError("Explicit target_id requires target_generation from tabs")
        if isinstance(target_generation, bool) or not isinstance(target_generation, int) or target_generation <= 0:
            raise ValueError("target_generation must be a positive integer")
        token = _REMOTE_READ_TARGET.set((session, target_id, target_generation))
        try:
            yield
        finally:
            _REMOTE_READ_TARGET.reset(token)

    @staticmethod
    def _read_operation(session, operation, payload):
        target = _REMOTE_READ_TARGET.get()
        if target is None or target[0] is not session:
            return operation, payload
        # A distinct operation is the mixed-version safety boundary. An old owner
        # must reject it, never ignore new fields and read the selected tab instead.
        return operation + "_targeted", {**payload, "target_id": target[1], "target_generation": target[2]}


class RemoteChromiumRuntimeAdapter(_RemoteReadTargetScope, BrowserRuntimeAdapter):
    """Proxy remote visible Chromium sessions to their exact viewport owner."""

    _capabilities = BrowserSessionCapabilities(
        supports_navigation=True,
        supports_screenshot=True,
        supports_coordinate_actions=True,
        supports_text_input=True,
        supports_key_input=True,
        supports_scroll=True,
        supports_history_navigation=True,
        supports_script_execution=True,
        supports_state_query=True,
        supports_snapshot=True,
        supports_ref_actions=True,
        supports_raw_mouse=True,
        supports_raw_keyboard=True,
        supports_drag_and_drop=True,
        supports_network_interception=True,
        supports_storage_management=True,
        supports_recording=True,
    )

    def supported_slot_types(self) -> tuple[str, ...]:
        return ("chromium_browser",)

    def supports(self, session: BaseViewportSession) -> bool:
        return isinstance(session, RemoteViewportSession) and session.slot_type == "chromium_browser"

    @staticmethod
    def _require_remote(session: BaseViewportSession) -> RemoteViewportSession:
        if not isinstance(session, RemoteViewportSession) or session.slot_type != "chromium_browser":
            raise TypeError("RemoteChromiumRuntimeAdapter requires RemoteViewportSession(chromium_browser)")
        return session

    def build_surface_session_contract(self, session: BaseViewportSession) -> SurfaceSessionContract:
        remote = self._require_remote(session)
        config = dict(getattr(remote, "config", {}) or {})
        viewport_id = _normalize_text(config.get("viewport_id")) or remote.session_id
        return SurfaceSessionContract(
            surface_session_id=f"surface:browser:{remote.session_id}",
            surface_kind=SurfaceKind.BROWSER,
            runtime_mode=BrowserRuntimeMode.CHROMIUM_ATTACHED,
            transport=BrowserTransport.ELECTRON_WEBSOCKET,
            attachment=SurfaceAttachmentMode.VISIBLE,
            status=_map_status(remote.status),
            browser_session_id=f"browser:{remote.session_id}",
            viewport_id=viewport_id,
            user_id=str(remote.user_id) if remote.user_id else None,
            owner_profile_id=remote.owner_profile_id,
            bound_ai_id=remote.bound_ai_id,
            browser_workspace_id=getattr(remote, "browser_workspace_id", None),
            spatial_mode=getattr(remote, "spatial_mode", None),
            authority_profile=getattr(remote, "authority_profile", None),
            authority_owner_kind=getattr(remote, "authority_owner_kind", None),
            semantic_owner_id=getattr(remote, "semantic_owner_id", None),
            operator_ai_id=getattr(remote, "operator_ai_id", None),
            handoff_policy=getattr(remote, "handoff_policy", None),
            interrupt_policy=getattr(remote, "interrupt_policy", None),
            created_at=remote.created_at,
            updated_at=remote.updated_at,
        )

    def build_browser_session_contract(self, session: BaseViewportSession) -> BrowserSessionContract:
        remote = self._require_remote(session)
        state = dict(getattr(remote, "state", {}) or {})
        surface = self.build_surface_session_contract(remote)
        return BrowserSessionContract(
            browser_session_id=surface.browser_session_id or f"browser:{remote.session_id}",
            surface_session_id=surface.surface_session_id,
            runtime_mode=BrowserRuntimeMode.CHROMIUM_ATTACHED,
            transport=BrowserTransport.ELECTRON_WEBSOCKET,
            attachment=SurfaceAttachmentMode.VISIBLE,
            status=_map_status(remote.status),
            viewport_id=surface.viewport_id,
            profile_strategy=BrowserProfileStrategy.USER_REUSE,
            current_target_id=_normalize_text(state.get("current_target_id")) or f"browser:{remote.session_id}",
            current_url=_normalize_text(state.get("current_url")),
            current_title=_normalize_text(state.get("current_title")),
            is_connected=bool(state.get("connected")),
            browser_workspace_id=getattr(remote, "browser_workspace_id", None),
            spatial_mode=getattr(remote, "spatial_mode", None),
            authority_profile=getattr(remote, "authority_profile", None),
            authority_owner_kind=getattr(remote, "authority_owner_kind", None),
            semantic_owner_id=getattr(remote, "semantic_owner_id", None),
            operator_ai_id=getattr(remote, "operator_ai_id", None),
            handoff_policy=getattr(remote, "handoff_policy", None),
            interrupt_policy=getattr(remote, "interrupt_policy", None),
            capabilities=self._capabilities,
            created_at=remote.created_at,
            updated_at=remote.updated_at,
        )

    async def execute_action(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        remote = self._require_remote(session)
        envelope = await remote.execute_browser_operation(
            "action",
            {"request": request.to_runtime_payload()},
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        raw_result = envelope.get("result") if isinstance(envelope.get("result"), dict) else {}
        payload = dict(raw_result.get("payload")) if isinstance(raw_result.get("payload"), dict) else {}
        for key in ("error_code", "status_code", "detail"):
            if key not in payload and envelope.get(key) is not None:
                payload[key] = envelope[key]
        error = _normalize_text(raw_result.get("error") or envelope.get("error"))
        success = bool(raw_result.get("success", envelope.get("success", True)))
        if success and request.kind is BrowserActionKind.SCREENSHOT:
            # This adapter is what live sessions resolve to, so the repeat check has to
            # run here as well: a fix living only in the local adapter never fires.
            payload = annotate_repeated_screenshot_frame(
                payload,
                runtime_state=get_browser_runtime_state_store(),
                browser_session_id=remote.session_id,
            )
        return BrowserActionResult(kind=request.kind, success=success, payload=payload, error=error)

    async def list_tabs(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        del policy
        remote = self._require_remote(session)
        result = await remote.handle_action("list_targets", {})
        if result.get("success") is False:
            raise RuntimeError(str(result.get("error") or "Remote Chromium target listing failed"))
        targets = result.get("targets")
        if not isinstance(targets, list):
            return []
        tabs: list[BrowserTabContract] = []
        for target in targets:
            if not isinstance(target, dict):
                continue
            target_id = _normalize_text(target.get("target_id") or target.get("targetId"))
            if target_id is None:
                continue
            tabs.append(
                BrowserTabContract(
                    target_id=target_id,
                    active=bool(target.get("active")),
                    target_generation=target.get("target_generation"),
                    url=_normalize_text(target.get("url")),
                    title=_normalize_text(target.get("title")),
                )
            )
        return tabs

    async def capture_snapshot(
        self,
        session: BaseViewportSession,
        options: BrowserSnapshotOptions,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserSnapshotContract:
        remote = self._require_remote(session)
        operation, payload = self._read_operation(remote, "snapshot", {"options": options.to_dict()})
        envelope = await remote.execute_browser_operation(
            operation,
            payload,
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        if envelope.get("success") is False:
            raise RuntimeError(str(envelope.get("error") or "Remote Chromium snapshot failed"))
        return BrowserSnapshotContract.from_runtime_payload(envelope.get("result"))

    async def extract(
        self,
        session: BaseViewportSession,
        kind: BrowserExtractKind,
        policy: BrowserPolicyContract,
        *,
        limit: int = 8,
        max_chars: int = 12000,
        operator_ai_id: str | None = None,
    ) -> dict[str, Any]:
        remote = self._require_remote(session)
        operation, payload = self._read_operation(remote, "extract", {"kind": kind.value, "limit": limit, "max_chars": max_chars})
        envelope = await remote.execute_browser_operation(
            operation,
            payload,
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        if envelope.get("success") is False:
            raise RuntimeError(str(envelope.get("error") or "Remote Chromium extraction failed"))
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("Remote Chromium extraction returned an invalid payload")
        return dict(result)

    async def capture_asset(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
        *,
        context: dict[str, Any] | None = None,
        operator_ai_id: str | None = None,
    ) -> dict[str, Any]:
        remote = self._require_remote(session)
        payload: dict[str, Any] = {"kind": kind, "params": dict(params)}
        owner_context = _asset_operation_context(context)
        if owner_context:
            payload["context"] = owner_context
        envelope = await remote.execute_browser_operation(
            "asset_capture",
            payload,
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        result = envelope.get("result")
        if isinstance(result, dict):
            return dict(result)
        return {
            "success": False,
            "kind": kind,
            "error_code": str(envelope.get("error_code") or "viewport_owner_browser_operation_failed"),
            "error": str(envelope.get("error") or "Remote Chromium asset capture returned an invalid payload"),
        }

    async def execute_native_command(
        self,
        session: BaseViewportSession,
        command: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del session, command, params, policy
        raise NotImplementedError("Remote Chromium native command proxying is not implemented")


class RemoteBrowserUseRuntimeAdapter(_RemoteReadTargetScope, BrowserRuntimeAdapter):
    """Proxy remote Browser-Use sessions to their exact viewport owner."""

    _capabilities = BrowserSessionCapabilities(
        supports_navigation=True,
        supports_screenshot=True,
        supports_coordinate_actions=True,
        supports_text_input=True,
        supports_key_input=True,
        supports_scroll=True,
        supports_history_navigation=True,
        supports_script_execution=True,
        supports_state_query=True,
        supports_snapshot=True,
        supports_ref_actions=True,
        supports_raw_mouse=True,
        supports_raw_keyboard=True,
        supports_drag_and_drop=True,
        supports_network_interception=False,
        supports_storage_management=False,
        supports_recording=False,
    )

    def supported_slot_types(self) -> tuple[str, ...]:
        return ("browser_use",)

    def supports(self, session: BaseViewportSession) -> bool:
        return isinstance(session, RemoteViewportSession) and session.slot_type == "browser_use"

    @staticmethod
    def _require_remote(session: BaseViewportSession) -> RemoteViewportSession:
        if not isinstance(session, RemoteViewportSession) or session.slot_type != "browser_use":
            raise TypeError("RemoteBrowserUseRuntimeAdapter requires RemoteViewportSession(browser_use)")
        return session

    def build_surface_session_contract(self, session: BaseViewportSession) -> SurfaceSessionContract:
        remote = self._require_remote(session)
        return SurfaceSessionContract(
            surface_session_id=f"surface:browser:{remote.session_id}",
            surface_kind=SurfaceKind.BROWSER,
            runtime_mode=_runtime_mode(remote),
            transport=BrowserTransport.CDP,
            attachment=SurfaceAttachmentMode.DETACHED,
            status=_map_status(remote.status),
            browser_session_id=f"browser:{remote.session_id}",
            viewport_id=remote.session_id,
            user_id=str(remote.user_id) if remote.user_id else None,
            owner_profile_id=remote.owner_profile_id,
            bound_ai_id=remote.bound_ai_id,
            browser_workspace_id=getattr(remote, "browser_workspace_id", None),
            spatial_mode=getattr(remote, "spatial_mode", None),
            authority_profile=getattr(remote, "authority_profile", None),
            authority_owner_kind=getattr(remote, "authority_owner_kind", None),
            semantic_owner_id=getattr(remote, "semantic_owner_id", None),
            operator_ai_id=getattr(remote, "operator_ai_id", None),
            handoff_policy=getattr(remote, "handoff_policy", None),
            interrupt_policy=getattr(remote, "interrupt_policy", None),
            created_at=remote.created_at,
            updated_at=remote.updated_at,
        )

    def build_browser_session_contract(self, session: BaseViewportSession) -> BrowserSessionContract:
        remote = self._require_remote(session)
        state = dict(getattr(remote, "state", {}) or {})
        return BrowserSessionContract(
            browser_session_id=f"browser:{remote.session_id}",
            surface_session_id=f"surface:browser:{remote.session_id}",
            runtime_mode=_runtime_mode(remote),
            transport=BrowserTransport.CDP,
            attachment=SurfaceAttachmentMode.DETACHED,
            status=_map_status(remote.status),
            viewport_id=remote.session_id,
            profile_strategy=_profile_strategy(remote),
            current_target_id=_normalize_text(state.get("current_target_id")),
            current_url=_normalize_text(state.get("current_url")),
            current_title=_normalize_text(state.get("current_title")),
            is_connected=bool(state.get("connected")),
            browser_workspace_id=getattr(remote, "browser_workspace_id", None),
            spatial_mode=getattr(remote, "spatial_mode", None),
            authority_profile=getattr(remote, "authority_profile", None),
            authority_owner_kind=getattr(remote, "authority_owner_kind", None),
            semantic_owner_id=getattr(remote, "semantic_owner_id", None),
            operator_ai_id=getattr(remote, "operator_ai_id", None),
            handoff_policy=getattr(remote, "handoff_policy", None),
            interrupt_policy=getattr(remote, "interrupt_policy", None),
            capabilities=self._capabilities,
            created_at=remote.created_at,
            updated_at=remote.updated_at,
        )

    async def execute_action(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        remote = self._require_remote(session)
        if request.kind is BrowserActionKind.EVALUATE:
            return await self._execute_remote_evaluate(session, request, policy, operator_ai_id=operator_ai_id)
        envelope = await remote.execute_browser_operation(
            "action",
            {"request": request.to_runtime_payload()},
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        raw_result = envelope.get("result") if isinstance(envelope.get("result"), dict) else {}
        payload = dict(raw_result.get("payload")) if isinstance(raw_result.get("payload"), dict) else {}
        for key in ("error_code", "status_code", "detail"):
            if key not in payload and envelope.get(key) is not None:
                payload[key] = envelope[key]
        error = _normalize_text(raw_result.get("error") or envelope.get("error"))
        success = bool(raw_result.get("success", envelope.get("success", True)))
        success, payload, error = _normalize_legacy_noneditable_printable_key_result(
            request,
            success=success,
            payload=payload,
            error=error,
        )
        return BrowserActionResult(kind=request.kind, success=success, payload=payload, error=error)

    async def _execute_remote_evaluate(self, session: BaseViewportSession, request: BrowserActionRequest,
                                       policy: BrowserPolicyContract, *, operator_ai_id: str | None) -> BrowserActionResult:
        async def execute(script: str) -> BrowserEvaluateTransportReply:
            outbound = _build_remote_browser_use_evaluate_execution_request(request, script=script)
            sent = await self.execute_action(session, outbound, policy, operator_ai_id=operator_ai_id)
            payload = dict(sent.payload)
            return BrowserEvaluateTransportReply(success=sent.success, result=payload.pop("result", None), error=sent.error, payload=payload)

        # The wrapper never rejects: an owner-reported SyntaxError means the script did not compile.
        execution = await execute_browser_evaluate_plan(plan_browser_evaluate_request(request), execute, is_compile_failure=remote_evaluate_reply_is_compile_failure)
        return BrowserActionResult(kind=request.kind, success=execution.success, payload=execution.payload, error=execution.error)

    async def list_tabs(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        del policy
        remote = self._require_remote(session)
        result = await remote.handle_action("list_targets", {})
        if result.get("success") is False:
            raise RuntimeError(str(result.get("error") or "Remote Browser-Use target listing failed"))
        targets = result.get("targets")
        if not isinstance(targets, list):
            return []
        tabs: list[BrowserTabContract] = []
        for target in targets:
            if not isinstance(target, dict):
                continue
            target_id = _normalize_text(target.get("target_id") or target.get("targetId"))
            if target_id is None:
                continue
            # runtime='user_chrome': how the tab joined the KAIT group (the owning process knows).
            origin = _normalize_text(target.get("origin"))
            owner_shared = target.get("ownerShared")
            tabs.append(
                BrowserTabContract(
                    target_id=target_id,
                    active=bool(target.get("active")),
                    target_generation=target.get("target_generation"),
                    url=_normalize_text(target.get("url")),
                    title=_normalize_text(target.get("title")),
                    origin=origin,
                    owner_shared=owner_shared if isinstance(owner_shared, bool) else None,
                )
            )
        return tabs

    async def capture_snapshot(
        self,
        session: BaseViewportSession,
        options: BrowserSnapshotOptions,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserSnapshotContract:
        remote = self._require_remote(session)
        operation, payload = self._read_operation(remote, "snapshot", {"options": options.to_dict()})
        envelope = await remote.execute_browser_operation(
            operation,
            payload,
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        if envelope.get("success") is False:
            raise RuntimeError(str(envelope.get("error") or "Remote Browser-Use snapshot failed"))
        return BrowserSnapshotContract.from_runtime_payload(envelope.get("result"))

    async def extract(
        self,
        session: BaseViewportSession,
        kind: BrowserExtractKind,
        policy: BrowserPolicyContract,
        *,
        limit: int = 8,
        max_chars: int = 12000,
        operator_ai_id: str | None = None,
    ) -> dict[str, Any]:
        remote = self._require_remote(session)
        operation, payload = self._read_operation(remote, "extract", {"kind": kind.value, "limit": limit, "max_chars": max_chars})
        envelope = await remote.execute_browser_operation(
            operation,
            payload,
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        if envelope.get("success") is False:
            raise RuntimeError(str(envelope.get("error") or "Remote Browser-Use extraction failed"))
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("Remote Browser-Use extraction returned an invalid payload")
        return dict(result)

    async def capture_asset(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
        *,
        context: dict[str, Any] | None = None,
        operator_ai_id: str | None = None,
    ) -> dict[str, Any]:
        remote = self._require_remote(session)
        payload: dict[str, Any] = {"kind": kind, "params": dict(params)}
        owner_context = _asset_operation_context(context)
        if owner_context:
            payload["context"] = owner_context
        envelope = await remote.execute_browser_operation(
            "asset_capture",
            payload,
            policy=policy.to_dict(),
            **_operator_context_kwargs(operator_ai_id),
        )
        result = envelope.get("result")
        if isinstance(result, dict):
            return dict(result)
        return {
            "success": False,
            "kind": kind,
            "error_code": str(envelope.get("error_code") or "viewport_owner_browser_operation_failed"),
            "error": str(envelope.get("error") or "Remote Browser-Use asset capture returned an invalid payload"),
        }

    async def execute_native_command(
        self,
        session: BaseViewportSession,
        command: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        del session, command, params, policy
        raise NotImplementedError("Remote Browser-Use native command proxying is not implemented")
