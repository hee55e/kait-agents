"""
Provider OAuth Resource

API wrapper for provider OAuth lifecycle endpoints.
"""

from typing import Any

from kait_os_main.kait_sdk.resources.base import BaseResource


class ProviderOAuthResource(BaseResource):
    """
    Provider OAuth API operations.

    Handles connect/status/profile/disconnect flows for provider OAuth.
    """

    async def start(
        self,
        provider: str,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> dict[str, Any]:
        """
        Start OAuth flow for a provider.

        Args:
            provider: Provider name
            profile_id: Optional profile ID
            auth_mode: Optional auth mode

        Returns:
            OAuth start payload
        """
        request_kwargs: dict[str, Any] = {}
        payload: dict[str, Any] = {}
        if profile_id is not None:
            payload["profile_id"] = profile_id
        if auth_mode is not None:
            payload["auth_mode"] = auth_mode
        if payload:
            request_kwargs["json"] = payload
        return await self._request(
            "POST",
            f"/api/v1/providers/{provider}/oauth/start",
            **request_kwargs,
        )

    async def complete(
        self,
        provider: str,
        state: str,
        redirect_url: str | None = None,
        code: str | None = None,
    ) -> dict[str, Any]:
        """
        Complete OAuth flow after callback.

        Args:
            provider: Provider name
            state: OAuth state token
            redirect_url: Optional redirect URL
            code: Optional auth code override

        Returns:
            OAuth completion result
        """
        payload: dict[str, Any] = {"state": state}
        if redirect_url is not None:
            payload["redirect_url"] = redirect_url
        if code is not None:
            payload["code"] = code
        return await self._request(
            "POST",
            f"/api/v1/providers/{provider}/oauth/complete",
            json=payload,
        )

    async def poll_device(self, provider: str, state: str) -> dict[str, Any]:
        """
        Poll device-code OAuth state.

        Args:
            provider: Provider name
            state: OAuth state token

        Returns:
            Device poll status
        """
        return await self._request(
            "POST",
            f"/api/v1/providers/{provider}/oauth/device/poll",
            json={"state": state},
        )

    async def cancel(self, provider: str, state: str) -> dict[str, Any]:
        """
        Cancel an in-progress OAuth flow.

        Args:
            provider: Provider name
            state: OAuth state token returned by ``start``

        Returns:
            Cancellation result
        """
        return await self._request(
            "POST",
            f"/api/v1/providers/{provider}/oauth/cancel",
            json={"state": state},
        )

    async def get_status(
        self,
        provider: str,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> dict[str, Any]:
        """
        Get OAuth connection status.

        Args:
            provider: Provider name
            profile_id: Optional profile ID
            auth_mode: Optional auth mode

        Returns:
            OAuth status payload
        """
        params: dict[str, Any] = {}
        if profile_id is not None:
            params["profile_id"] = profile_id
        if auth_mode is not None:
            params["auth_mode"] = auth_mode
        return await self._request(
            "GET",
            f"/api/v1/providers/{provider}/oauth/status",
            params=params or None,
        )

    async def list_profiles(self, provider: str, auth_mode: str | None = None) -> dict[str, Any]:
        """
        List OAuth profiles for provider.

        Args:
            provider: Provider name
            auth_mode: Optional auth mode

        Returns:
            OAuth profiles payload
        """
        return await self._request(
            "GET",
            f"/api/v1/providers/{provider}/oauth/profiles",
            params={"auth_mode": auth_mode} if auth_mode is not None else None,
        )

    async def update_profile(
        self,
        provider: str,
        profile_id: str,
        updates: dict[str, Any],
        *,
        auth_mode: str | None = None,
    ) -> dict[str, Any]:
        """
        Update user-managed metadata for an OAuth profile.

        Args:
            provider: Provider name
            profile_id: Stable provider profile ID
            updates: Profile fields accepted by the backend profile-update schema
            auth_mode: Optional provider auth mode

        Returns:
            Updated profile payload
        """
        return await self._request(
            "PATCH",
            f"/api/v1/providers/{provider}/oauth/profiles/{profile_id}",
            params={"auth_mode": auth_mode} if auth_mode is not None else None,
            json=updates,
        )

    async def disconnect(
        self,
        provider: str,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> dict[str, Any]:
        """
        Disconnect OAuth session.

        Args:
            provider: Provider name
            profile_id: Optional profile ID
            auth_mode: Optional auth mode

        Returns:
            Disconnect result
        """
        params: dict[str, Any] = {}
        if profile_id is not None:
            params["profile_id"] = profile_id
        if auth_mode is not None:
            params["auth_mode"] = auth_mode
        return await self._request(
            "DELETE",
            f"/api/v1/providers/{provider}/oauth",
            params=params or None,
        )

    async def get_last_error(self, provider: str) -> dict[str, Any]:
        """
        Fetch last OAuth error for provider.

        Args:
            provider: Provider name

        Returns:
            Last OAuth error payload
        """
        return await self._request(
            "GET",
            f"/api/v1/providers/{provider}/oauth/last_error",
        )
