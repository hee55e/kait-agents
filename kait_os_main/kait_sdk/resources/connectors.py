"""
Connectors Resource

API wrapper for OAuth/MCP connector management.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.kait_sdk.models import (
    ConnectorCreateRequest,
    ConnectorCreateResponse,
    ConnectorDetail,
    ConnectorSummary,
    ConnectorUpdateRequest,
    OAuthStartResponse,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class ConnectorResource(BaseResource):
    """
    Connectors API operations.

    Manage OAuth2 connectors and MCP servers for external integrations.
    """

    async def list(
        self,
        state: str = "available",
    ) -> list[ConnectorSummary]:
        """
        List connectors.

        Args:
            state: Filter by state - "available", "active", or "all"
                   - available: connectors defined in manifest (default)
                   - active: user's connected connectors
                   - all: merged list with is_connected flag

        Returns:
            List of ConnectorSummary

        Example:
            >>> # List available connectors
            >>> available = await client.connectors.list()
            >>> # List user's active connectors
            >>> active = await client.connectors.list(state="active")
            >>> # List all with connection status
            >>> all_connectors = await client.connectors.list(state="all")
        """
        response = await self._request("GET", "/api/v1/connectors", params={"state": state})
        connectors_data = response.get("connectors", [])
        return [ConnectorSummary(**item) for item in connectors_data]

    async def get(self, connector_id: str) -> ConnectorDetail:
        """
        Get connector details.

        Args:
            connector_id: Connector ID

        Returns:
            ConnectorDetail
        """
        response = await self._request("GET", f"/api/v1/connectors/{connector_id}")
        return ConnectorDetail(**response)

    async def create(
        self,
        connector_data: ConnectorCreateRequest,
    ) -> ConnectorCreateResponse:
        """
        Create custom connector.

        Args:
            connector_data: Connector creation data

        Returns:
            ConnectorCreateResponse

        Example:
            >>> from kait_os_main.kait_sdk.models import ConnectorCreateRequest
            >>> connector = await client.connectors.create(
            ...     ConnectorCreateRequest(
            ...         connector_id="my-connector",
            ...         display_name="My Connector",
            ...         oauth_config={...}
            ...     )
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/connectors/",
            json=connector_data.model_dump(exclude_none=True),
        )
        return ConnectorCreateResponse(**response)

    async def update(
        self,
        connector_id: str,
        connector_update: ConnectorUpdateRequest,
    ) -> dict[str, Any]:
        """
        Update connector metadata.

        Args:
            connector_id: Connector ID
            connector_update: Update data

        Returns:
            Update result
        """
        response = await self._request(
            "PATCH",
            f"/api/v1/connectors/{connector_id}",
            json=connector_update.model_dump(exclude_none=True),
        )
        return response

    async def delete(self, connector_id: str) -> None:
        """
        Delete connector.

        Args:
            connector_id: Connector ID
        """
        await self._request("DELETE", f"/api/v1/connectors/{connector_id}")

    async def start_oauth(self, connector_id: str) -> OAuthStartResponse:
        """
        Start OAuth authentication flow.

        Args:
            connector_id: Connector ID

        Returns:
            OAuthStartResponse with auth URL

        Example:
            >>> result = await client.connectors.start_oauth("google")
            >>> print(f"Please visit: {result.auth_url}")
        """
        response = await self._request(
            "POST",
            f"/api/v1/connectors/auth/{connector_id}/start",
        )
        return OAuthStartResponse(**response)

    async def cancel_oauth_attempt(
        self,
        connector_id: str,
        oauth_attempt_id: str,
    ) -> dict[str, Any]:
        """Cancel an in-flight connector OAuth attempt owned by the current user."""
        return await self._request(
            "POST",
            f"/api/v1/connectors/auth/{connector_id}/attempt/cancel",
            json={"oauth_attempt_id": oauth_attempt_id},
        )

    async def list_tools(self, connector_id: str) -> dict[str, Any]:
        """
        List tools available from a connector.

        Args:
            connector_id: Connector ID

        Returns:
            Dict with connector_id and tools list

        Example:
            >>> tools = await client.connectors.list_tools("user-mcp-exa-123")
            >>> for tool in tools["tools"]:
            ...     print(f"{tool['name']}: {tool['description']}")
        """
        return await self._request(
            "GET",
            f"/api/v1/connectors/{connector_id}/tools",
        )

    async def register_tool(
        self,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """
        Register a single tool from a connector.

        Args:
            connector_id: Connector ID
            tool_name: Name of the tool to register

        Returns:
            Registered tool info

        Example:
            >>> result = await client.connectors.register_tool(
            ...     "user-mcp-exa-123",
            ...     "web_search_exa"
            ... )
        """
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/tools/register",
            json={"tool_name": tool_name},
        )

    async def unregister_tool(
        self,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """
        Remove a registered tool from a connector.

        Args:
            connector_id: Connector ID
            tool_name: Name of the tool to remove

        Returns:
            Removal result

        Example:
            >>> result = await client.connectors.unregister_tool(
            ...     "user-mcp-exa-123",
            ...     "web_search_exa"
            ... )
        """
        return await self._request(
            "DELETE",
            f"/api/v1/connectors/{connector_id}/tools/{tool_name}",
        )

    async def list_available(self) -> list[ConnectorSummary]:
        """
        List manifest-defined connectors.

        Returns:
            List of available connectors
        """
        response = await self._request("GET", "/api/v1/connectors/available")
        connectors_data = response.get("connectors", [])
        return [ConnectorSummary(**item) for item in connectors_data]

    async def list_active(self) -> list[ConnectorSummary]:
        """
        List currently connected connectors for the authenticated user.

        Returns:
            List of active connectors
        """
        response = await self._request("GET", "/api/v1/connectors/active")
        connectors_data = response.get("connectors", [])
        return [ConnectorSummary(**item) for item in connectors_data]

    async def register_all_tools(self, connector_id: str) -> dict[str, Any]:
        """
        Register all connector tools from a connector in one call.

        Args:
            connector_id: Connector ID

        Returns:
            Registration result with tool count
        """
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/tools/register-all",
        )

    async def register_all_mcp_tools(self, connector_id: str) -> dict[str, Any]:
        """
        Register all MCP tools from a connector in one call.

        Legacy compatibility wrapper that preserves the historic MCP-specific route.

        Args:
            connector_id: Connector ID

        Returns:
            Registration result with tool count
        """
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/mcp/register",
        )

    async def remove_all_mcp_tools(self, connector_id: str) -> dict[str, Any]:
        """
        Remove all registered MCP tools from a connector.

        Args:
            connector_id: Connector ID

        Returns:
            Removal result
        """
        return await self._request(
            "DELETE",
            f"/api/v1/connectors/{connector_id}/mcp/tools",
        )

    async def save_token_to_env(self, connector_id: str, env_var_name: str) -> dict[str, Any]:
        """
        Save connector access token into encrypted user environment variables.

        Args:
            connector_id: Connector ID
            env_var_name: Destination environment variable key

        Returns:
            Save result with usage hint
        """
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/save-to-env",
            json={"env_var_name": env_var_name},
        )

    async def set_credentials(
        self,
        connector_id: str,
        client_id: str,
        client_secret: str,
    ) -> dict[str, Any]:
        """
        Store user-level OAuth client credentials for a connector.

        Args:
            connector_id: Connector ID
            client_id: OAuth client id
            client_secret: OAuth client secret

        Returns:
            Credential configuration result
        """
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/credentials",
            json={"client_id": client_id, "client_secret": client_secret},
        )

    async def get_credentials_status(self, connector_id: str) -> dict[str, Any]:
        """
        Check whether connector OAuth credentials are ready.

        Args:
            connector_id: Connector ID

        Returns:
            Credential readiness status
        """
        return await self._request(
            "GET",
            f"/api/v1/connectors/{connector_id}/credentials/status",
        )

    async def connect_credentials(self, connector_id: str) -> dict[str, Any]:
        """
        Activate a complete server-owned typed credential set for this user.

        Args:
            connector_id: Connector ID

        Returns:
            Credential connection result
        """
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/credentials/connect",
        )

    async def delete_credentials(self, connector_id: str) -> dict[str, Any]:
        """
        Delete user-level connector credentials.

        Args:
            connector_id: Connector ID

        Returns:
            Deletion status
        """
        return await self._request(
            "DELETE",
            f"/api/v1/connectors/{connector_id}/credentials",
        )

    async def set_token(
        self,
        connector_id: str,
        token: str,
        *,
        refresh_token: str | None = None,
        expires_in: int | None = None,
        expires_at: str | None = None,
        runtime_env_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """
        Set token for token-type connectors.

        Args:
            connector_id: Connector ID
            token: Provider token value
            refresh_token: Optional refresh token for connectors that support it
            expires_in: Optional expiry in seconds
            expires_at: Optional ISO-8601 expiry datetime
            runtime_env_overrides: Optional extra runtime env values (for example Slack team id)

        Returns:
            Connector token registration result
        """
        payload: dict[str, Any] = {"token": token}
        if refresh_token is not None:
            payload["refresh_token"] = refresh_token
        if expires_in is not None:
            payload["expires_in"] = expires_in
        if expires_at is not None:
            payload["expires_at"] = expires_at
        if runtime_env_overrides is not None:
            payload["runtime_env_overrides"] = runtime_env_overrides
        return await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/token",
            json=payload,
        )

    async def get_token_status(self, connector_id: str) -> dict[str, Any]:
        """
        Get token readiness status for token-type connectors.

        Args:
            connector_id: Connector ID

        Returns:
            Token readiness status
        """
        return await self._request(
            "GET",
            f"/api/v1/connectors/{connector_id}/token/status",
        )

    async def enable_gmail_watch(self, watch: dict[str, Any]) -> dict[str, Any]:
        """Enable Gmail history notifications for an owned connector instance."""
        return await self._request(
            "POST",
            "/api/v1/connectors/gmail/watch",
            json=watch,
        )

    async def get_gmail_watch_status(self, connector_instance_id: str) -> dict[str, Any]:
        """Get Gmail watch state for an owned connector instance."""
        return await self._request(
            "GET",
            "/api/v1/connectors/gmail/watch",
            params={"connector_instance_id": connector_instance_id},
        )

    async def disable_gmail_watch(
        self,
        connector_instance_id: str,
        *,
        local_cleanup_confirmed: bool = False,
    ) -> dict[str, Any]:
        """Disable Gmail watch state after optional provider-side cleanup."""
        return await self._request(
            "DELETE",
            "/api/v1/connectors/gmail/watch",
            params={
                "connector_instance_id": connector_instance_id,
                "local_cleanup_confirmed": local_cleanup_confirmed,
            },
        )

    async def sync_gmail_history(self, connector_instance_id: str) -> dict[str, Any]:
        """Run an explicit Gmail history recovery sync."""
        return await self._request(
            "POST",
            "/api/v1/connectors/gmail/sync",
            json={"connector_instance_id": connector_instance_id},
        )

    async def list_config_presets(self) -> dict[str, Any]:
        """List the account's connector snapshots and default preset ID."""
        return await self._request("GET", "/api/v1/connectors/config-presets")

    async def create_config_preset(self, preset: dict[str, Any]) -> dict[str, Any]:
        """Store a named snapshot and return the updated collection."""
        return await self._request("POST", "/api/v1/connectors/config-presets", json=preset)

    async def get_config_preset(self, preset_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/connectors/config-presets/{preset_id}")

    async def update_config_preset(self, preset_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        return await self._request("PATCH", f"/api/v1/connectors/config-presets/{preset_id}", json=updates)

    async def delete_config_preset(self, preset_id: str) -> dict[str, Any]:
        """Return the remaining collection, including any change to the default."""
        return await self._request("DELETE", f"/api/v1/connectors/config-presets/{preset_id}")

    async def set_default_config_preset(self, preset_id: str | None) -> dict[str, Any]:
        """Set the default for new processors, or clear it with None."""
        return await self._request(
            "PUT", "/api/v1/connectors/config-presets/default", json={"preset_id": preset_id}
        )

    async def preview_config_preset(self, preview: dict[str, Any]) -> dict[str, Any]:
        """Preview a merge or replacement without activating it."""
        return await self._request("POST", "/api/v1/connectors/config-presets/preview", json=preview)

    async def capture_config_preset(self, source: dict[str, Any]) -> dict[str, Any]:
        """Read a processor's snapshot and exclusions without saving a preset."""
        return await self._request("POST", "/api/v1/connectors/config-presets/capture", json=source)

    async def create_connector_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        """Create a reusable connector profile and its initial revision."""
        return await self._request(
            "POST",
            "/api/v1/connectors/profiles",
            json=profile,
        )

    async def list_connector_profiles(self) -> dict[str, Any]:
        """List connector profiles owned by the current user."""
        return await self._request("GET", "/api/v1/connectors/profiles")

    async def import_connector_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        """Import a portable connector profile payload."""
        return await self._request(
            "POST",
            "/api/v1/connectors/profiles/import",
            json=profile,
        )

    async def preview_effective_connector_profile(self, preview: dict[str, Any]) -> dict[str, Any]:
        """Resolve an effective connector profile without persisting it."""
        return await self._request(
            "POST",
            "/api/v1/connectors/profiles/effective-preview",
            json=preview,
        )

    async def get_connector_profile(self, profile_id: str) -> dict[str, Any]:
        """Get a connector profile and its revisions."""
        return await self._request(
            "GET",
            f"/api/v1/connectors/profiles/{profile_id}",
        )

    async def update_connector_profile(
        self,
        profile_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        """Update connector profile metadata."""
        return await self._request(
            "PATCH",
            f"/api/v1/connectors/profiles/{profile_id}",
            json=updates,
        )

    async def delete_connector_profile(self, profile_id: str) -> None:
        """Delete an owned connector profile."""
        await self._request(
            "DELETE",
            f"/api/v1/connectors/profiles/{profile_id}",
        )

    async def list_connector_profile_revisions(self, profile_id: str) -> list[dict[str, Any]]:
        """List immutable revisions for an owned connector profile."""
        response = await self._request(
            "GET",
            f"/api/v1/connectors/profiles/{profile_id}/revisions",
        )
        if not isinstance(response, list):
            raise TypeError("connector profile revisions response must be a list")
        return response

    async def create_connector_profile_revision(
        self,
        profile_id: str,
        revision: dict[str, Any],
    ) -> dict[str, Any]:
        """Create a new immutable revision for an owned connector profile."""
        return await self._request(
            "POST",
            f"/api/v1/connectors/profiles/{profile_id}/revisions",
            json=revision,
        )

    async def export_connector_profile(
        self,
        profile_id: str,
        *,
        revision_id: str | None = None,
    ) -> dict[str, Any]:
        """Export a portable connector profile payload."""
        params = {"revision_id": revision_id} if revision_id is not None else None
        return await self._request(
            "GET",
            f"/api/v1/connectors/profiles/{profile_id}/export",
            params=params,
        )

    async def get_ai_connector_profile_assignment(self, ai_instance_id: str) -> dict[str, Any] | None:
        """Get the connector profile assignment for an owned AI instance."""
        return await self._request(
            "GET",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/assignment",
        )

    async def assign_ai_connector_profile(
        self,
        ai_instance_id: str,
        assignment: dict[str, Any],
    ) -> dict[str, Any]:
        """Assign a connector profile to an owned AI instance."""
        return await self._request(
            "PUT",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/assignment",
            json=assignment,
        )

    async def remove_ai_connector_profile_assignment(self, ai_instance_id: str) -> None:
        """Remove an owned AI instance's connector profile assignment."""
        await self._request(
            "DELETE",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/assignment",
        )

    async def list_ai_connector_connections(self, ai_instance_id: str) -> dict[str, Any]:
        """List connector-instance bindings for an owned AI instance."""
        return await self._request(
            "GET",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/connections",
        )

    async def bind_ai_connector_connection(
        self,
        ai_instance_id: str,
        connector_id: str,
        connector_instance_id: str,
    ) -> dict[str, Any]:
        """Bind an owned connector instance at an AI connector use site."""
        return await self._request(
            "PUT",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/connections/{connector_id}",
            json={"connector_instance_id": connector_instance_id},
        )

    async def remove_ai_connector_connection(
        self,
        ai_instance_id: str,
        connector_id: str,
    ) -> None:
        """Remove a connector-instance binding from an owned AI instance."""
        await self._request(
            "DELETE",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/connections/{connector_id}",
        )

    async def list_ai_connector_overrides(
        self,
        ai_instance_id: str,
        *,
        processor_id: str | None = None,
    ) -> dict[str, Any]:
        """List connector use-site overrides for an owned AI instance."""
        params = {"processor_id": processor_id} if processor_id is not None else None
        return await self._request(
            "GET",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/overrides",
            params=params,
        )

    async def upsert_ai_connector_override(
        self,
        ai_instance_id: str,
        override: dict[str, Any],
    ) -> dict[str, Any]:
        """Create or update a connector use-site override."""
        return await self._request(
            "PUT",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/overrides",
            json=override,
        )

    async def remove_ai_connector_override(
        self,
        ai_instance_id: str,
        override_id: str,
    ) -> None:
        """Remove a connector use-site override from an owned AI instance."""
        await self._request(
            "DELETE",
            f"/api/v1/connectors/profiles/ai/{ai_instance_id}/overrides/{override_id}",
        )

    async def list_messenger_channels(self) -> dict[str, Any]:
        """
        List messenger bridge channels for current user.

        Returns:
            Channel list response
        """
        return await self._request("GET", "/api/v1/connectors/messenger/channels")

    async def create_messenger_channel(self, channel: dict[str, Any]) -> dict[str, Any]:
        """
        Create a messenger bridge channel.

        Args:
            channel: Channel creation payload

        Returns:
            Created channel information
        """
        return await self._request("POST", "/api/v1/connectors/messenger/channels", json=channel)

    async def get_messenger_channel(self, channel_id: str) -> dict[str, Any]:
        """
        Get messenger bridge channel detail.

        Args:
            channel_id: Messenger channel UUID

        Returns:
            Channel detail
        """
        return await self._request(
            "GET",
            f"/api/v1/connectors/messenger/channels/{channel_id}",
        )

    async def confirm_messenger_channel_manual_setup(self, channel_id: str) -> dict[str, Any]:
        """Attest that provider-side manual webhook setup is complete."""
        return await self._request(
            "POST",
            f"/api/v1/connectors/messenger/channels/{channel_id}/manual-setup-confirm",
        )

    async def update_messenger_channel_routing(
        self,
        channel_id: str,
        session_binding_mode: str,
        bound_session_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Update routing policy for a messenger channel.

        Args:
            channel_id: Messenger channel UUID
            session_binding_mode: "auto", "latest", or "session"
            bound_session_id: Fixed session id when mode is "session"

        Returns:
            Updated channel detail
        """
        payload: dict[str, Any] = {"session_binding_mode": session_binding_mode}
        if bound_session_id:
            payload["bound_session_id"] = bound_session_id
        return await self._request(
            "PUT",
            f"/api/v1/connectors/messenger/channels/{channel_id}/routing",
            json=payload,
        )

    async def pin_messenger_channel_message(
        self,
        channel_id: str,
        chat_id: str,
        message_id: str,
        *,
        pinned: bool = True,
        thread_id: str | None = None,
        notify: bool | None = None,
    ) -> dict[str, Any]:
        """
        Pin or unpin a messenger channel message.

        Args:
            channel_id: Messenger channel UUID
            chat_id: Platform chat or channel ID
            message_id: Target message ID
            pinned: True to pin, False to unpin
            thread_id: Optional thread identifier
            notify: Optional platform notification flag

        Returns:
            Message action result payload
        """
        target: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        if thread_id is not None:
            target["thread_id"] = thread_id
        payload: dict[str, Any] = {"target": target, "pinned": pinned}
        if notify is not None:
            payload["notify"] = notify
        return await self._request(
            "POST",
            f"/api/v1/connectors/messenger/channels/{channel_id}/actions/pin",
            json=payload,
        )

    async def add_messenger_channel_reaction(
        self,
        channel_id: str,
        chat_id: str,
        message_id: str,
        emoji: str,
        *,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Add a reaction to a messenger channel message.

        Args:
            channel_id: Messenger channel UUID
            chat_id: Platform chat or channel ID
            message_id: Target message ID
            emoji: Emoji or reaction identifier
            thread_id: Optional thread identifier

        Returns:
            Message action result payload
        """
        target: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        if thread_id is not None:
            target["thread_id"] = thread_id
        return await self._request(
            "POST",
            f"/api/v1/connectors/messenger/channels/{channel_id}/actions/reaction",
            json={"target": target, "emoji": emoji},
        )

    async def delete_messenger_channel(self, channel_id: str) -> None:
        """
        Delete a messenger bridge channel.

        Args:
            channel_id: Messenger channel UUID
        """
        await self._request(
            "DELETE",
            f"/api/v1/connectors/messenger/channels/{channel_id}",
        )

    async def list_messenger_platforms(self) -> dict[str, Any]:
        """
        List supported messenger platforms.

        Returns:
            Supported platform metadata
        """
        return await self._request("GET", "/api/v1/connectors/messenger/platforms")

    async def get_messenger_runtime_state(self) -> dict[str, Any]:
        """
        Get account-scoped messenger ingress runtime state.

        Returns:
            Messenger runtime state payload
        """
        return await self._request("GET", "/api/v1/connectors/messenger/runtime/state")

    async def emergency_stop_messenger_runtime(
        self,
        *,
        pause_messenger_ingress: bool = True,
        cancel_active_executions: bool = True,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """
        Emergency-stop messenger ingress and optionally cancel active executions.

        Returns:
            Runtime control result payload
        """
        payload: dict[str, Any] = {
            "pause_messenger_ingress": pause_messenger_ingress,
            "cancel_active_executions": cancel_active_executions,
        }
        if reason is not None:
            payload["reason"] = reason
        return await self._request(
            "POST",
            "/api/v1/connectors/messenger/runtime/emergency-stop",
            json=payload,
        )

    async def resume_messenger_runtime(self) -> dict[str, Any]:
        """
        Resume messenger ingress after an emergency stop.

        Returns:
            Runtime control result payload
        """
        return await self._request("POST", "/api/v1/connectors/messenger/runtime/resume")
