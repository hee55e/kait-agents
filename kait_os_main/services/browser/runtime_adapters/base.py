from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from kait_os_main.contracts.browser import (
    BrowserExtractKind,
    BrowserActionRequest,
    BrowserActionResult,
    BrowserPolicyContract,
    BrowserSessionContract,
    BrowserSnapshotContract,
    BrowserSnapshotOptions,
    BrowserTabContract,
    SurfaceSessionContract,
)
from kait_os_main.core.viewport.base import BaseViewportSession


class BrowserRuntimeAdapter(ABC):
    """Runtime adapter interface behind the browser authority service."""

    def _semantic_target_payload(self, request: BrowserActionRequest) -> dict[str, Any]:
        if request.ref_hint is not None:
            selector_hint = getattr(request.ref_hint, "selector_hint", None)
            payload = {
                "role": request.ref_hint.role,
                "name": request.ref_hint.name,
                "nth": 0 if selector_hint else request.ref_hint.nth or 0,
            }
            element_token = getattr(request.ref_hint, "element_token", None)
            if element_token:
                payload["element_token"] = element_token
            if selector_hint:
                # Snapshot selectors already narrow the match set; retaining nth breaks identity.
                payload["selector"] = selector_hint
            return payload
        if request.target is None:
            raise RuntimeError("Semantic target or snapshot ref metadata is required")
        if request.target.ref is not None and not any(
            value is not None
            for value in (
                request.target.selector,
                request.target.role,
                request.target.name,
                request.target.text,
                request.target.near_text,
            )
        ):
            raise RuntimeError(f"Ref '{request.target.ref}' requires browser.snapshot first")
        # The frame chain selects the document a script runs in; it is not part of the in-document match.
        return {key: value for key, value in request.target.to_dict().items() if key != "frame_selector"}

    @asynccontextmanager
    async def explicit_target_scope(
        self,
        session: BaseViewportSession,
        target_id: str | None,
        target_generation: int | None,
        policy: BrowserPolicyContract,
    ) -> AsyncIterator[None]:
        """Run enclosed runtime calls on an exact tab, which may be in the background.

        Runtimes that cannot pin every enclosed call to that tab must fail closed
        rather than act on whichever tab is currently focused.
        """
        del session, target_generation, policy
        if target_id is not None:
            from kait_os_main.services.browser.interaction import BrowserBackgroundTargetUnsupportedError

            raise BrowserBackgroundTargetUnsupportedError(
                "This browser runtime cannot run commands on an explicit tab; use tab_select first.",
                payload={"target_id": target_id, "side_effect_started": False},
            )
        yield

    @abstractmethod
    def supported_slot_types(self) -> tuple[str, ...]:
        """Return slot types owned by this adapter."""

    @abstractmethod
    def supports(self, session: BaseViewportSession) -> bool:
        """Return True when this adapter can manage the given viewport session."""

    @abstractmethod
    def build_surface_session_contract(self, session: BaseViewportSession) -> SurfaceSessionContract:
        """Project a viewport/runtime session into the surface-session contract."""

    @abstractmethod
    def build_browser_session_contract(self, session: BaseViewportSession) -> BrowserSessionContract:
        """Project a viewport/runtime session into the browser-session contract."""

    @abstractmethod
    async def execute_action(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserActionResult:
        """Execute a canonical browser action through this runtime adapter."""

    async def capture_pre_action_evidence(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
    ) -> dict[str, Any] | None:
        """Capture compact read-only evidence used only for bounded timeout acknowledgement.

        The default intentionally records nothing. Adapters may opt in for mutation
        kinds whose exact postcondition can be checked without repeating the action.
        """
        del session, request, policy
        return None

    async def verify_timed_out_mutation(
        self,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        pre_action_evidence: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Return a bounded, read-only acknowledgement after a mutation timeout.

        Implementations must not retry or re-dispatch the original mutation. Exact
        committed/not-applied/partial evidence may be returned; otherwise use
        ``effect_status=unknown`` and keep recovery unsafe.
        """
        del session, request, policy, pre_action_evidence
        return {
            "effect_status": "unknown",
            "acknowledgement": {
                "status": "unknown",
                "reason": "postcondition_not_observable",
            },
        }

    @abstractmethod
    async def capture_snapshot(
        self,
        session: BaseViewportSession,
        options: BrowserSnapshotOptions,
        policy: BrowserPolicyContract,
        *,
        operator_ai_id: str | None = None,
    ) -> BrowserSnapshotContract:
        """Capture a browser snapshot through this runtime adapter."""

    @abstractmethod
    async def list_tabs(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        """List currently active browser targets/tabs as owned by the runtime adapter."""

    async def list_tab_identities(
        self,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
    ) -> list[BrowserTabContract]:
        """Complete tab enumeration for target binding: id, active and generation.

        Called before every mutation, so adapters whose ``list_tabs`` also refreshes
        page state must override this with a cheap enumeration. Titles may be raw.
        """
        return await self.list_tabs(session, policy)

    @abstractmethod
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
        """Extract AI-friendly structured browser payloads."""

    @abstractmethod
    async def execute_native_command(
        self,
        session: BaseViewportSession,
        command: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Execute a runtime-native browser command surface without re-modeling it."""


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
        """Capture a browser asset through the runtime owner when locality matters."""
        del session, kind, params, policy, context, operator_ai_id
        raise NotImplementedError("This browser runtime does not proxy authority-owned asset capture")

    async def probe_point_for_asset_candidates(
        self,
        session: BaseViewportSession,
        x: float,
        y: float,
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Read-only point probe for browser asset capture candidates.

        Implementations must keep this behind adapter-owned deterministic code and must
        not expose raw browser automation APIs through the public browser tool contract.
        """
        del session, x, y, policy
        raise NotImplementedError("This browser runtime does not support point asset probing")

    async def click_and_collect_download(
        self,
        session: BaseViewportSession,
        x: float,
        y: float,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Click a browser point and collect a completed download file under adapter control."""
        del session, x, y, params, policy
        raise NotImplementedError("This browser runtime does not support controlled download collection")

    async def select_copy_to_asset(
        self,
        session: BaseViewportSession,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Extract selected/copyable page text for asset materialization."""
        del session, params, policy
        raise NotImplementedError("This browser runtime does not support selection/text asset capture")

    async def manage_network(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Manage browser network interception/routes for runtimes that support it."""
        del session, kind, params, policy
        raise NotImplementedError("This browser runtime does not support network management")

    async def manage_storage(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Manage browser cookies/localStorage/sessionStorage for runtimes that support it."""
        del session, kind, params, policy
        raise NotImplementedError("This browser runtime does not support storage management")

    async def manage_recording(
        self,
        session: BaseViewportSession,
        kind: str,
        params: dict[str, Any],
        policy: BrowserPolicyContract,
    ) -> dict[str, Any]:
        """Start/stop/list runtime observation recordings for runtimes that support it."""
        del session, kind, params, policy
        raise NotImplementedError("This browser runtime does not support recording management")

    async def append_recording_event(
        self,
        session: BaseViewportSession,
        event: str,
        payload: dict[str, Any],
    ) -> None:
        """Append an action event to any active runtime recording. Default is no-op."""
        del session, event, payload
