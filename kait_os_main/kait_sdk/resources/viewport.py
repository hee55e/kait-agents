"""
Viewport Resource

API wrapper for Universal Viewport System.
"""

from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.models import (
    SessionActionRequest,
    SessionActionResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    SessionInfoResponse,
    SessionListResponse,
    SlotListResponse,
    TerminalSessionListResponse,
    SSEEvent,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ViewportResource(BaseResource):
    """Viewport API operations."""

    async def list_apps(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List the current user's persisted viewport applications."""
        return await self._request(
            "GET",
            "/api/v1/viewport/apps",
            params={"limit": limit, "offset": offset},
        )

    async def get_app_capture_snapshot(self, token: str) -> dict[str, Any]:
        """Resolve a signed viewport-app capture descriptor without API auth."""
        return await self._request(
            "GET",
            "/api/v1/viewport/apps/capture-snapshot",
            auth_required=False,
            params={"token": token},
        )

    async def get_app(self, app_id: str) -> dict[str, Any]:
        """Return one persisted viewport application."""
        return await self._request("GET", f"/api/v1/viewport/apps/{app_id}")

    async def list_app_versions(self, app_id: str) -> dict[str, Any]:
        """List durable versions for one persisted viewport application."""
        return await self._request("GET", f"/api/v1/viewport/apps/{app_id}/versions")

    async def get_app_version(self, app_id: str, version: int) -> dict[str, Any]:
        """Return one durable persisted viewport application version."""
        return await self._request(
            "GET",
            f"/api/v1/viewport/apps/{app_id}/versions/{version}",
        )


    async def list_slots(self) -> SlotListResponse:
        response = await self._request("GET", "/api/v1/viewport/slots")
        return SlotListResponse(**response)

    async def create_session(self, request: SessionCreateRequest) -> SessionCreateResponse:
        response = await self._request(
            "POST",
            "/api/v1/viewport/sessions",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return SessionCreateResponse(**response)

    async def list_sessions(self) -> SessionListResponse:
        response = await self._request("GET", "/api/v1/viewport/sessions")
        return SessionListResponse(**response)

    async def get_session(self, session_id: UUID) -> SessionInfoResponse:
        response = await self._request("GET", f"/api/v1/viewport/sessions/{session_id}")
        return SessionInfoResponse(**response)

    async def delete_session(self, session_id: UUID) -> dict:
        return await self._request("DELETE", f"/api/v1/viewport/sessions/{session_id}")

    async def action(self, session_id: UUID, request: SessionActionRequest) -> SessionActionResponse:
        response = await self._request(
            "POST",
            f"/api/v1/viewport/sessions/{session_id}/action",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return SessionActionResponse(**response)

    async def stream_events(self, session_id: UUID) -> AsyncGenerator[SSEEvent, None]:
        from kait_os_main.kait_sdk.streaming import parse_sse_stream

        headers = await self._auth.get_headers()
        async with self._http_client.stream(
            "GET",
            f"{self._base_url}/api/v1/viewport/sessions/{session_id}/stream",
            headers=headers,
        ) as response:
            if response.status_code >= 400:
                from kait_os_main.kait_sdk.exceptions import KAITAPIException

                raise KAITAPIException.from_response(response)

            async for event in parse_sse_stream(response):
                yield event

    async def list_terminal_sessions(self) -> TerminalSessionListResponse:
        response = await self._request("GET", "/api/v1/viewport/terminal-sessions")
        return TerminalSessionListResponse(**response)

    async def stats(self) -> dict:
        return await self._request("GET", "/api/v1/viewport/stats")

    async def get_browser_runtimes(self) -> dict[str, object]:
        """Per browser runtime: whether BROWSER_CONFIG allows it and whether this machine can run it."""
        return await self._request("GET", "/api/v1/viewport/browser/runtimes")

    # ---- the owner's browser connector (runtime='user_chrome'): approve once, then manage ----

    async def pair_browser(self, browser: str | None = None) -> dict[str, object]:
        """Open the connector's approval page (a code and one [Allow]) in the owner's Chrome/Edge."""
        body: dict[str, object] = {"browser": browser} if browser else {}
        return await self._request("POST", "/api/v1/viewport/browser/connector/pair", json=body)

    async def get_browser_pairing(self, pairing_id: str) -> dict[str, object]:
        return await self._request("GET", f"/api/v1/viewport/browser/connector/pairings/{pairing_id}")

    async def list_browser_trusts(self) -> dict[str, object]:
        """The account's paired browsers and whether each is connected now."""
        return await self._request("GET", "/api/v1/viewport/browser/connector/trusts")

    async def revoke_browser_trust(self, trust_id: str) -> dict[str, object]:
        """[연결 해제]: effective at once; says whether the browser confirmed it."""
        return await self._request("DELETE", f"/api/v1/viewport/browser/connector/trusts/{trust_id}")

    async def set_default_browser_trust(self, trust_id: str) -> dict[str, object]:
        return await self._request("POST", f"/api/v1/viewport/browser/connector/trusts/{trust_id}/default")

    async def resume_browser_trust(self, trust_id: str) -> dict[str, object]:
        """[다시 연결]: the no-approval reconnect page for a paired browser."""
        return await self._request("POST", f"/api/v1/viewport/browser/connector/trusts/{trust_id}/resume")
