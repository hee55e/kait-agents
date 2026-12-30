"""MCP exposure of the canonical management operations.

The management registry in :mod:`kait_os_main.ai_management_operations` is the
single owner of what can be done. This module only gives that registry an MCP
surface: it never re-implements an operation, never widens a scope, and never
invents a resource path.

Authentication is the configured local principal (``MCP_USER_ID``), the same
principal the other MCP tools already act as. A short-lived token is minted for
that principal's own account, so an MCP caller can never reach resources the
configured account does not own. HTTP ownership remains authoritative.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from kait_os_main import ai_management_operations as management
from kait_os_main.core.exceptions import AuthenticationError
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.utils.logger import get_logger

logger = get_logger("mcp_management")

# Management tools are namespaced so an MCP client can grant them separately
# from the cognitive-pipeline gateway tool.
DISCOVER_TOOL = "kait_management_discover"
CALL_TOOL = "kait_management_call"


def resolve_api_base_url() -> str:
    """Resolve the KAIT API origin the management client must call.

    ``MCP_BASE_URL`` is a legacy default that can point at a port the API does
    not listen on (this repository's ``.env`` carries ``:8001`` while the API
    serves ``:17801``), so it is never trusted blindly. An explicit management
    URL wins, then the API's own configured host/port, then loopback.
    """
    for name in ("KAIT_API_BASE_URL", "KAIT_MANAGEMENT_BASE_URL"):
        value = str(os.getenv(name, "")).strip()
        if value:
            return value.rstrip("/")
    try:
        from kait_os_main.core.config import config

        host = str(getattr(config, "HOST", "") or "127.0.0.1").strip()
        port = int(getattr(config, "PORT", 17801) or 17801)
    except (ImportError, AttributeError, TypeError, ValueError):
        host, port = "127.0.0.1", 17801
    if host in {"0.0.0.0", "::", ""}:
        host = "127.0.0.1"
    return f"http://{host}:{port}"


@asynccontextmanager
async def management_client() -> AsyncIterator[Any]:
    """Yield an authenticated SDK client for the configured MCP principal."""
    from kait_os_main.crud.auth import crud_user
    from kait_os_main.kait_sdk.client import KAITClient
    from kait_os_main.mcp_tools import resolve_mcp_user_id
    from kait_os_main.services.system.authn.runtime.security import create_access_token

    user_id = resolve_mcp_user_id()
    async with AsyncSessionLocal() as db:
        user = await crud_user.get_user(db, user_id)
        if user is None:
            raise AuthenticationError("Configured MCP principal does not resolve to an active account")
        email = str(getattr(user, "email", "") or "").strip()
        if not email:
            raise AuthenticationError("Configured MCP principal has no account email")

    client = KAITClient(base_url=resolve_api_base_url(), token=create_access_token({"sub": email}))
    try:
        yield client
    finally:
        await client.__aexit__(None, None, None)


def discovery_payload() -> dict[str, Any]:
    """Offline inventory; no SDK, no credentials, no network."""
    return {
        "schema": management.VERSION,
        "success": True,
        "operations": management.mcp_tools(),
        "count": len(management.operations()),
    }


async def call_operation(name: str, arguments: Mapping[str, Any] | None = None, *, confirm: bool = False) -> dict[str, Any]:
    """Dispatch one named management operation as the configured principal."""
    if not isinstance(name, str) or not name.strip():
        return management.failure("management", "invalid_arguments", "Operation name is required; call discover first.")
    payload = dict(arguments or {})
    if not isinstance(payload, Mapping):
        return management.failure(name, "invalid_arguments", "Arguments must be a JSON object.")
    try:
        async with management_client() as client:
            return await management.dispatch(client, name, payload, confirm=confirm)
    except AuthenticationError as exc:
        return management.failure(name, "authentication_failed", str(exc))
    except Exception as exc:  # boundary: never leak transport detail to an MCP caller
        logger.error("MCP management call failed: operation=%s error_type=%s", name, type(exc).__name__, exc_info=True)
        return management.failure(name, "execution_failed", "Management operation failed; see server logs.")


def register(mcp: Any) -> None:
    """Attach the two management tools to an existing FastMCP instance."""

    @mcp.tool
    async def kait_management_discover() -> dict[str, Any]:
        """List every management operation this account can call, with input schemas.

        Offline and credential-free: use it before calling anything, then pass an
        operation's exact ``name`` to ``kait_management_call``.
        """
        return discovery_payload()

    @mcp.tool
    async def kait_management_call(
        operation: str,
        arguments: dict[str, Any] | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Run one management operation against this account's own KAIT resources.

        Args:
            operation: Exact name from ``kait_management_discover`` (for example
                ``processor.bulk-update``).
            arguments: That operation's input object, matching its inputSchema.
            confirm: Required ``true`` only for destructive operations.
        """
        return await call_operation(operation, arguments, confirm=confirm)
