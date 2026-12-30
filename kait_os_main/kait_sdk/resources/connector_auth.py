# kait_sdk/resources/connector_auth.py
# Connector OAuth authentication resource

from typing import Any

from ..models.connector_auth import (
    DynamicAuthRequest,
    DynamicAuthResponse,
    DynamicCallbackRequest,
    OAuthStartResponse,
)
from .base import BaseResource


class ConnectorAuthResource(BaseResource):
    """
    Manage connector OAuth2 authentication.

    This resource handles OAuth flows for integrating external services
    like Google, Notion, GitHub, etc. with KAIT.

    OAuth Flow:
    1. Call start_oauth() to get authorization_url
    2. Redirect user to authorization_url
    3. User authorizes on provider's site
    4. Provider redirects back to KAIT callback
    5. KAIT exchanges code for access token
    6. Token is stored and connector is activated
    """

    async def start_oauth(
        self,
        connector_id: str,
    ) -> OAuthStartResponse:
        """
        Start OAuth flow for a connector.

        This initiates the OAuth2 authorization code flow with PKCE.
        The returned authorization_url should be opened in a browser
        where the user can authorize the connector.

        Args:
            connector_id: Connector ID from manifest.json
                         (e.g., "google", "notion", "github")

        Returns:
            OAuthStartResponse with authorization_url and state

        Raises:
            HTTPException: 404 if connector not found
            HTTPException: 400 if connector doesn't support OAuth2
            HTTPException: 500 if OAuth credentials not configured

        Example:
            >>> # Start OAuth for Google connector
            >>> response = await client.connector_auth.start_oauth("google")
            >>> print(f"Please visit: {response.authorization_url}")
            >>> # User visits URL, authorizes, and is redirected back
            >>> # Backend handles callback automatically

        Note:
            The callback is handled server-side. After successful authorization,
            the user is redirected to the frontend settings page with status.
        """
        response = await self._request(
            "POST",
            f"/api/v1/connectors/auth/{connector_id}/start",
        )
        return OAuthStartResponse(**response)

    async def get_authorization_url(
        self,
        connector_id: str,
    ) -> OAuthStartResponse:
        """
        Alias for start_oauth() - get authorization URL.

        Args:
            connector_id: Connector ID

        Returns:
            OAuthStartResponse

        Example:
            >>> auth_info = await client.connector_auth.get_authorization_url("notion")
            >>> # Redirect user to auth_info.authorization_url
        """
        return await self.start_oauth(connector_id)

    async def start_dynamic_oauth(
        self,
        request: DynamicAuthRequest,
    ) -> DynamicAuthResponse:
        """
        Start OAuth flow for a dynamic MCP connector.

        Dynamic connectors are not predefined in manifest.json.
        Instead, they are created on-the-fly with a custom MCP server URL.

        Args:
            request: Dynamic auth request with display_name, mcp_server_url

        Returns:
            DynamicAuthResponse with authorization_url and state

        Example:
            >>> response = await client.connector_auth.start_dynamic_oauth(
            ...     DynamicAuthRequest(
            ...         display_name="My Custom Connector",
            ...         mcp_server_url="https://my-mcp-server.com",
            ...         description="Custom integration"
            ...     )
            ... )
            >>> # Open response.authorization_url in browser
        """
        # Dynamic OAuth flow is handled via POST /dynamic-callback
        # This is a placeholder for future implementation
        raise NotImplementedError(
            "Dynamic OAuth flow requires custom implementation. "
            "Use manifest-based connectors via start_oauth() instead."
        )

    async def complete_dynamic_callback(
        self,
        callback_request: DynamicCallbackRequest,
    ) -> dict[str, Any]:
        """
        Complete dynamic OAuth callback (POST endpoint).

        This is called by the frontend after OAuth provider redirects back
        with authorization code.

        Args:
            callback_request: Code and state from OAuth redirect

        Returns:
            Created connector information

        Example:
            >>> # Called by frontend after OAuth redirect
            >>> result = await client.connector_auth.complete_dynamic_callback(
            ...     DynamicCallbackRequest(
            ...         code="auth_code_from_provider",
            ...         state="oauth_state_token"
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/connectors/auth/dynamic-callback",
            json=callback_request.model_dump(mode="json"),
        )
        return response

    def build_oauth_popup_url(
        self,
        authorization_url: str,
        width: int = 600,
        height: int = 700,
    ) -> str:
        """
        Helper to build JavaScript popup window parameters.

        Use this in frontend to open OAuth in a centered popup window.

        Args:
            authorization_url: The authorization URL from start_oauth()
            width: Popup window width (default: 600)
            height: Popup window height (default: 700)

        Returns:
            JavaScript window.open() compatible string

        Example:
            >>> response = await client.connector_auth.start_oauth("google")
            >>> popup_params = client.connector_auth.build_oauth_popup_url(
            ...     response.authorization_url
            ... )
            >>> # In frontend JavaScript:
            >>> # window.open(authorization_url, 'oauth', popup_params)
        """
        params = {
            "width": width,
            "height": height,
            "left": f"(screen.width - {width}) / 2",
            "top": f"(screen.height - {height}) / 2",
            "toolbar": "no",
            "menubar": "no",
            "scrollbars": "yes",
            "resizable": "yes",
        }
        return ",".join(f"{k}={v}" for k, v in params.items())

    async def revoke_connector(
        self,
        connector_id: str,
    ) -> dict[str, str]:
        """
        Revoke OAuth token and disconnect connector.

        This removes the stored access token and deactivates the connector.
        Note: This doesn't revoke the token on the provider's side.

        Args:
            connector_id: Connector ID to revoke

        Returns:
            Success message

        Example:
            >>> # Disconnect Google connector
            >>> result = await client.connector_auth.revoke_connector("google")
            >>> print(result["message"])
        """
        return await self._request(
            "DELETE",
            f"/api/v1/connectors/{connector_id}",
        )

    async def refresh_token(
        self,
        connector_id: str,
    ) -> dict[str, Any]:
        """
        Refresh OAuth access token.

        If the connector has a refresh token, this will exchange it
        for a new access token.

        Args:
            connector_id: Connector ID

        Returns:
            Updated token information

        Raises:
            HTTPException: If refresh token not available or refresh fails

        Example:
            >>> # Refresh expired Google token
            >>> result = await client.connector_auth.refresh_token("google")
            >>> print("Token refreshed successfully")
        """
        raise NotImplementedError(
            "Token refresh is currently handled automatically by backend. Manual refresh endpoint not yet exposed."
        )
