"""
User Executor Config Resource

API wrapper for user-specific execution configuration.
"""

from typing import Any, Literal
from uuid import UUID

from kait_os_main.kait_sdk.models.user_executor_config import (
    AttachmentSchema,
    DefaultConfigValues,
    UserExecutorConfig,
    UserExecutorConfigUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class UserExecutorConfigResource(BaseResource):
    """
    User Executor Config operations.

    Manages user-specific execution settings:
    - Iteration limits
    - Timeouts
    - Streaming configuration
    - Debug flags
    - Attachment parsing
    """

    async def get(self) -> UserExecutorConfig:
        """
        Get current user's executor configuration.

        Returns:
            UserExecutorConfig with current settings

        Example:
            >>> config = await client.user_executor_config.get()
            >>> print(f"Max iterations: {config.max_iterations}")
            >>> print(f"Streaming enabled: {config.streaming_enabled}")
        """
        response = await self._request("GET", "/api/v1/users/me/executor-config")
        return UserExecutorConfig(**response)

    async def update(self, update: UserExecutorConfigUpdate) -> UserExecutorConfig:
        """
        Update executor configuration.

        Args:
            update: Configuration updates (only specified fields will be updated)

        Returns:
            Updated UserExecutorConfig

        Example:
            >>> from kait_os_main.kait_sdk.models import UserExecutorConfigUpdate
            >>> config = await client.user_executor_config.update(
            ...     UserExecutorConfigUpdate(
            ...         max_iterations=200,
            ...         streaming_enabled=True,
            ...         debug_tool_calls=True
            ...     )
            ... )
            >>> print(f"Updated: {config.max_iterations} iterations")
        """
        response = await self._request(
            "PUT",
            "/api/v1/users/me/executor-config",
            json=update.model_dump(exclude_none=True),
        )
        return UserExecutorConfig(**response)

    async def reset(self) -> UserExecutorConfig:
        """
        Reset configuration to default values.

        Returns:
            UserExecutorConfig with default values

        Example:
            >>> config = await client.user_executor_config.reset()
            >>> print("Configuration reset to defaults")
        """
        response = await self._request("POST", "/api/v1/users/me/executor-config/reset")
        return UserExecutorConfig(**response)

    async def get_defaults(self) -> DefaultConfigValues:
        """
        Get default configuration values and limits.

        Returns:
            DefaultConfigValues with default settings and min/max limits

        Example:
            >>> defaults = await client.user_executor_config.get_defaults()
            >>> print(f"Default max iterations: {defaults.max_iterations}")
            >>> print(f"Limits: {defaults.limits}")
        """
        response = await self._request("GET", "/api/v1/users/me/executor-config/defaults")
        return DefaultConfigValues(**response)

    async def get_with_keys(self) -> UserExecutorConfig:
        """
        Get executor config from deprecated with-keys endpoint.

        Returns:
            UserExecutorConfig payload
        """
        response = await self._request("GET", "/api/v1/users/me/executor-config/with-keys")
        return UserExecutorConfig(**response)

    async def get_attachment_schema(self) -> AttachmentSchema:
        """
        Get attachment parser settings schema for UI.

        Returns:
            Typed attachment schema payload
        """
        response = await self._request("GET", "/api/v1/users/me/executor-config/attachment-schema")
        return AttachmentSchema(**response)

    async def get_workspace_canvas_state(self) -> dict[str, Any]:
        """
        Get persisted canvas workspace snapshot.

        Returns:
            {"state": ..., "updated_at": ..., "ignored_stale": ...}
        """
        return await self._request("GET", "/api/v1/users/me/executor-config/workspace-canvas-state")

    async def update_workspace_canvas_state(self, state: dict[str, Any] | None) -> dict[str, Any]:
        """
        Persist canvas workspace snapshot.

        Args:
            state: Snapshot payload or None to clear

        Returns:
            {"state": ..., "updated_at": ..., "ignored_stale": ...}
        """
        return await self._request(
            "PUT",
            "/api/v1/users/me/executor-config/workspace-canvas-state",
            json={"state": state},
        )

    async def clear_workspace_canvas_state(self) -> dict[str, Any]:
        """
        Clear persisted canvas workspace snapshot.
        """
        return await self.update_workspace_canvas_state(None)

    async def get_segment_templates_schema(self) -> dict[str, Any]:
        """
        Get segment template schema.

        Returns:
            Segment template schema payload
        """
        return await self._request("GET", "/api/v1/users/me/executor-config/segment-templates")

    async def get_segment_templates_current(self) -> dict[str, Any]:
        """
        Get current user's segment template preferences.

        Returns:
            Current segment template mapping
        """
        return await self._request("GET", "/api/v1/users/me/executor-config/segment-templates/current")

    async def update_segment_templates(self, templates: dict[str, str]) -> dict[str, Any]:
        """
        Update segment template preferences.

        Args:
            templates: Mapping from segment type to template name

        Returns:
            Updated segment templates payload
        """
        return await self._request(
            "PUT",
            "/api/v1/users/me/executor-config/segment-templates",
            json=templates,
        )

    async def reset_segment_template(self, type_name: str) -> dict[str, Any]:
        """
        Reset template preference for one segment type.

        Args:
            type_name: Segment type name

        Returns:
            Updated segment templates payload
        """
        return await self._request(
            "DELETE",
            f"/api/v1/users/me/executor-config/segment-templates/{type_name}",
        )

    async def get_segment_style_schema(self) -> dict[str, Any]:
        """
        Get segment style schema.

        Returns:
            Segment style schema payload
        """
        return await self._request("GET", "/api/v1/users/me/executor-config/segment-styles/schema")

    async def get_segment_styles_current(self) -> dict[str, Any]:
        """
        Get current user's segment styles.

        Returns:
            Current segment style payload
        """
        return await self._request("GET", "/api/v1/users/me/executor-config/segment-styles/current")

    async def update_segment_style(
        self,
        type_name: str,
        variables: dict[str, str] | None = None,
        custom_css: str | None = None,
    ) -> dict[str, Any]:
        """
        Update style for one segment type.

        Args:
            type_name: Segment type name
            variables: CSS variable mapping
            custom_css: Custom CSS text

        Returns:
            Updated segment style payload
        """
        payload: dict[str, Any] = {}
        if variables is not None:
            payload["variables"] = variables
        if custom_css is not None:
            payload["customCss"] = custom_css
        return await self._request(
            "PUT",
            f"/api/v1/users/me/executor-config/segment-styles/{type_name}",
            json=payload,
        )

    async def reset_segment_style(self, type_name: str) -> dict[str, Any]:
        """
        Reset style for one segment type.

        Args:
            type_name: Segment type name

        Returns:
            Updated segment style payload
        """
        return await self._request(
            "DELETE",
            f"/api/v1/users/me/executor-config/segment-styles/{type_name}",
        )

    async def list_style_presets(self) -> dict[str, Any]:
        """
        List built-in and user-defined style presets.

        Returns:
            Style preset payload
        """
        return await self._request("GET", "/api/v1/users/me/executor-config/style-presets")

    async def create_style_preset(
        self,
        name: str,
        segment_type: str,
        variables: dict[str, str] | None = None,
        custom_css: str = "",
    ) -> dict[str, Any]:
        """
        Create a user style preset.

        Args:
            name: Preset name
            segment_type: Segment type name
            variables: CSS variable mapping
            custom_css: Custom CSS text

        Returns:
            Created preset payload
        """
        return await self._request(
            "POST",
            "/api/v1/users/me/executor-config/style-presets",
            json={
                "name": name,
                "segmentType": segment_type,
                "variables": variables or {},
                "customCss": custom_css,
            },
        )

    async def update_style_preset(
        self,
        preset_id: str,
        name: str | None = None,
        variables: dict[str, str] | None = None,
        custom_css: str | None = None,
    ) -> dict[str, Any]:
        """
        Update an existing user style preset.

        Args:
            preset_id: Preset ID
            name: New preset name
            variables: Updated CSS variable mapping
            custom_css: Updated custom CSS

        Returns:
            Updated preset payload
        """
        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        if variables is not None:
            payload["variables"] = variables
        if custom_css is not None:
            payload["customCss"] = custom_css
        return await self._request(
            "PUT",
            f"/api/v1/users/me/executor-config/style-presets/{preset_id}",
            json=payload,
        )

    async def delete_style_preset(self, preset_id: str) -> dict[str, Any]:
        """
        Delete a user style preset.

        Args:
            preset_id: Preset ID

        Returns:
            Remaining preset payload
        """
        return await self._request(
            "DELETE",
            f"/api/v1/users/me/executor-config/style-presets/{preset_id}",
        )

    async def get_auxiliary_intelligence(self) -> dict[str, Any]:
        """Read task settings, available connections and task identifiers for this user."""
        return await self._request("GET", "/api/v1/users/me/executor-config/auxiliary-intelligence")

    async def update_auxiliary_intelligence(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Replace only the settings object; a null task model inherits the user default."""
        return await self._request(
            "PUT", "/api/v1/users/me/executor-config/auxiliary-intelligence", json=settings,
        )

    async def get_tool_authorization(self) -> dict[str, Any]:
        """Read the current Owner tool-authorization document."""
        return await self._request("GET", "/api/v1/users/me/executor-config/tool-authorization")

    async def update_tool_authorization(
        self,
        *,
        expected_revision: int,
        baseline: Literal["allow", "ask", "deny"],
        rules: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """CAS-replace the complete Owner tool-authorization document."""
        return await self._request(
            "PUT",
            "/api/v1/users/me/executor-config/tool-authorization",
            json={
                "expected_revision": expected_revision,
                "baseline": baseline,
                "rules": rules,
            },
        )

    async def resolve_effective_tool_authorization(
        self,
        *,
        tool_name: str,
        action: str | None = None,
        connector_instance_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Preview the effective authorization decision for one verified target."""
        payload: dict[str, Any] = {"tool_name": tool_name}
        if action is not None:
            payload["action"] = action
        if connector_instance_id is not None:
            payload["connector_instance_id"] = str(connector_instance_id)
        return await self._request(
            "POST",
            "/api/v1/users/me/executor-config/tool-authorization/effective",
            json=payload,
        )
