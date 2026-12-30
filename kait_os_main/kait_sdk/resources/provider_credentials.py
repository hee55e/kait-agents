"""Provider credential projection resource."""

from typing import Any

from kait_os_main.kait_sdk.resources.base import BaseResource


class ProviderCredentialsResource(BaseResource):
    """Read the authenticated user's masked provider credential projection."""

    async def list(self) -> dict[str, Any]:
        """List provider auth methods and masked credential/account state."""
        return await self._request("GET", "/api/v1/providers/credentials")
