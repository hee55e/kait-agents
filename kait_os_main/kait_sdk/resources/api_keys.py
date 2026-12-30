"""
API Keys Resource

API key management - create, list, update, and delete API keys for authentication.
"""

import builtins
from typing import Any
from uuid import UUID

from kait_os_main.kait_sdk.resources.base import BaseResource


class APIKeysResource(BaseResource):
    """
    API Keys Management Resource

    Provides methods for managing API keys for authentication.
    API keys can be used for server-to-server authentication instead of JWT tokens.
    """

    async def list(self) -> dict[str, Any]:
        """
        List all API keys for the authenticated user.

        Returns:
            Dict containing:
                - keys: List of API key objects (without raw key)

        Example:
            >>> result = await client.api_keys.list()
            >>> for key in result['keys']:
            >>>     print(f"{key['name']}: {key['key_prefix']}***")
        """
        response = await self._request("GET", "/api/v1/users/me/api-keys")
        return response

    async def get(self, key_id: UUID) -> dict[str, Any]:
        """
        Get details of a specific API key.

        Args:
            key_id: UUID of the API key

        Returns:
            Dict containing API key details (without raw key)

        Example:
            >>> key_detail = await client.api_keys.get(key_id)
            >>> print(f"Key: {key_detail['name']}, Active: {key_detail['is_active']}")
        """
        response = await self._request("GET", f"/api/v1/users/me/api-keys/{key_id}")
        return response

    async def create(
        self, name: str, description: str | None = None, scopes: builtins.list[str] | None = None
    ) -> dict[str, Any]:
        """
        Create a new API key.

        Args:
            name: Name/label for the API key (required)
            description: Optional description
            scopes: Optional list of permission scopes

        Returns:
            Dict containing:
                - key: The raw API key (only returned on creation!)
                - key_id: UUID of the created key
                - key_prefix: Prefix for identification
                - name, description, scopes, etc.

        Warning:
            The raw 'key' field is ONLY returned on creation.
            Store it securely - it cannot be retrieved again.

        Example:
            >>> result = await client.api_keys.create(
            ...     name="Production Server Key",
            ...     description="API key for production deployment",
            ...     scopes=["read", "write"]
            ... )
            >>> print(f"Save this key: {result['key']}")  # Only shown once!
        """
        payload = {"name": name}
        if description is not None:
            payload["description"] = description
        if scopes is not None:
            payload["scopes"] = scopes

        response = await self._request("POST", "/api/v1/users/me/api-keys", json=payload)
        return response

    async def update(
        self,
        key_id: UUID,
        name: str | None = None,
        description: str | None = None,
        scopes: builtins.list[str] | None = None,
        is_active: bool | None = None,
    ) -> dict[str, Any]:
        """
        Update an existing API key's metadata or status.

        Args:
            key_id: UUID of the API key to update
            name: New name (optional)
            description: New description (optional)
            scopes: New scopes (optional)
            is_active: Enable/disable the key (optional)

        Returns:
            Dict containing updated API key details

        Note:
            Cannot update the raw key itself - only metadata and active status.

        Example:
            >>> updated = await client.api_keys.update(
            ...     key_id=key_id,
            ...     name="Updated Key Name",
            ...     is_active=False  # Disable the key
            ... )
        """
        payload = {}
        if name is not None:
            payload["name"] = name
        if description is not None:
            payload["description"] = description
        if scopes is not None:
            payload["scopes"] = scopes
        if is_active is not None:
            payload["is_active"] = is_active

        response = await self._request("PUT", f"/api/v1/users/me/api-keys/{key_id}", json=payload)
        return response

    async def delete(self, key_id: UUID) -> dict[str, Any]:
        """
        Delete (revoke) an API key.

        Args:
            key_id: UUID of the API key to delete

        Returns:
            Dict with success status

        Note:
            This performs a soft-delete (revoke). The key becomes inactive
            and can no longer be used for authentication.

        Example:
            >>> await client.api_keys.delete(key_id)
            >>> print("API key revoked successfully")
        """
        response = await self._request("DELETE", f"/api/v1/users/me/api-keys/{key_id}")
        return response
