"""
Auth Resource

Authentication-related operations beyond basic login/register.
"""

from typing import Any

from kait_os_main.kait_sdk.resources.base import BaseResource


class AuthResource(BaseResource):
    """
    Authentication Resource

    Provides additional authentication-related operations.
    Basic login/register are available directly on KAITClient.
    """

    async def update_profile(
        self,
        full_name: str | None = None,
        username: str | None = None,
        description: str | None = None,
        profile_image_url: str | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        """
        Update current user's profile.

        Args:
            full_name: Full name
            username: Username
            description: User description/bio
            profile_image_url: Profile image URL
            **kwargs: Additional profile fields

        Returns:
            Dict containing updated user information

        Example:
            >>> updated_user = await client.auth.update_profile(
            ...     full_name="John Doe",
            ...     username="johndoe",
            ...     description="AI enthusiast"
            ... )
            >>> print(f"Updated: {updated_user['full_name']}")

        Note:
            Only provided fields will be updated. Omitted fields remain unchanged.
        """
        payload = {}
        if full_name is not None:
            payload["full_name"] = full_name
        if username is not None:
            payload["username"] = username
        if description is not None:
            payload["description"] = description
        if profile_image_url is not None:
            payload["profile_image_url"] = profile_image_url

        # Add any additional kwargs
        payload.update(kwargs)

        response = await self._request("PUT", "/api/v1/auth/me", json=payload)
        return response

    async def get_me(self) -> dict[str, Any]:
        """
        Get current authenticated user info.

        This is an alternative to client.get_current_user().

        Returns:
            Dict containing current user information

        Example:
            >>> user = await client.auth.get_me()
            >>> print(f"Logged in as: {user['email']}")
        """
        response = await self._request("GET", "/api/v1/auth/me")
        return response

    async def logout(self) -> dict[str, Any]:
        """
        Logout (clear local token).

        Note:
            This only clears the local token from the SDK client.
            JWT tokens are stateless and cannot be invalidated server-side.

        Returns:
            Dict with success status

        Example:
            >>> result = await client.auth.logout()
            >>> print("Logged out successfully")
        """
        # Clear the token from auth manager
        self._auth.clear_token()
        return {"success": True, "message": "Logged out successfully"}

    async def list_social_providers(self) -> dict[str, Any]:
        """
        List enabled social auth providers.

        Returns:
            Provider list payload
        """
        return await self._request("GET", "/api/v1/auth/social/providers")

    async def list_social_accounts(self) -> dict[str, Any]:
        """
        List current user's linked social accounts.

        Returns:
            Linked account status payload
        """
        return await self._request("GET", "/api/v1/auth/social/accounts")

    async def list_social_audit(self, limit: int = 20) -> dict[str, Any]:
        """
        List social auth audit events for current user.

        Args:
            limit: Max event count (1-100)

        Returns:
            Audit event payload
        """
        return await self._request("GET", "/api/v1/auth/social/audit", params={"limit": limit})

    async def start_social_link(
        self,
        provider: str,
        state_metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """
        Start social account link flow.

        Args:
            provider: Social provider name
            state_metadata: Optional state metadata

        Returns:
            OAuth start payload
        """
        return await self._request(
            "POST",
            f"/api/v1/auth/social/{provider}/start",
            json={"intent": "link", "state_metadata": state_metadata or {}},
        )

    async def start_social_login(
        self,
        provider: str,
        state_metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """
        Start social login flow.

        Args:
            provider: Social provider name
            state_metadata: Optional state metadata

        Returns:
            OAuth start payload
        """
        return await self._request(
            "POST",
            f"/api/v1/auth/social/{provider}/start-login",
            json={"state_metadata": state_metadata or {}},
        )

    async def unlink_social(self, provider: str) -> dict[str, Any]:
        """
        Unlink social account from current user.

        Args:
            provider: Social provider name

        Returns:
            Unlink result payload
        """
        return await self._request("DELETE", f"/api/v1/auth/social/{provider}")
