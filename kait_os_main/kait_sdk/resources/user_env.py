"""
User Environment Variables Resource

API wrapper for user environment variable management.
"""

import builtins
import json
from typing import Any

from kait_os_main.kait_sdk.models import (
    EnvVar,
    EnvVarBatchCreate,
    EnvVarCreate,
    EnvVarUpdate,
)
from kait_os_main.kait_sdk.resources.base import BaseResource
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.services.system.config_provider import parse_legacy_allowed_directories


class UserEnvResource(BaseResource):
    """
    User Environment Variables API operations.

    Manage user-specific environment variables (API keys, settings, etc.).
    """

    _FILESYSTEM_CONFIG_KEY = "FILESYSTEM_CONFIG"
    _FILESYSTEM_ALLOWED_DIRECTORIES_KEY = "FILESYSTEM_ALLOWED_DIRECTORIES"
    _VALID_FILESYSTEM_POLICIES = {"allow", "ask", "deny"}

    async def list(self) -> list[EnvVar]:
        """
        List user environment variables.

        Returns:
            List of EnvVar

        Example:
            >>> vars = await client.user_env.list()
            >>> for var in vars:
            ...     print(f"{var.key}: {var.value_masked or var.value}")
        """
        response = await self._request("GET", "/api/v1/users/me/env")
        return [EnvVar(**item) for item in response.get("variables", [])]

    async def get(self, key: str) -> EnvVar:
        """
        Get environment variable by key.

        Args:
            key: Variable key

        Returns:
            EnvVar
        """
        response = await self._request("GET", f"/api/v1/users/me/env/{key}")
        return EnvVar(**response)

    async def create(self, env_var: EnvVarCreate) -> EnvVar:
        """
        Create environment variable.

        Args:
            env_var: Variable creation data

        Returns:
            Created EnvVar

        Example:
            >>> from kait_os_main.kait_sdk.models import EnvVarCreate
            >>> var = await client.user_env.create(
            ...     EnvVarCreate(
            ...         key="MY_API_KEY",
            ...         value="sk-...",
            ...         is_secret=True
            ...     )
            ... )
        """
        await self._request(
            "POST",
            "/api/v1/users/me/env",
            json=env_var.model_dump(mode="json"),
        )
        # Re-fetch to get actual EnvVar
        return await self.get(env_var.key)

    async def update(self, key: str, env_var: EnvVarUpdate) -> EnvVar:
        """
        Update environment variable.

        Args:
            key: Variable key
            env_var: Update data

        Returns:
            Updated EnvVar
        """
        await self._request(
            "PUT",
            f"/api/v1/users/me/env/{key}",
            json=env_var.model_dump(mode="json", exclude_none=True),
        )
        return await self.get(key)

    async def delete(self, key: str) -> None:
        """
        Delete environment variable.

        Args:
            key: Variable key
        """
        await self._request("DELETE", f"/api/v1/users/me/env/{key}")

    async def batch_create(self, batch_data: EnvVarBatchCreate) -> dict[str, Any]:
        """
        Batch create environment variables.

        Args:
            batch_data: Batch creation data

        Returns:
            Batch result

        Example:
            >>> from kait_os_main.kait_sdk.models import EnvVarBatchCreate, EnvVarCreate
            >>> result = await client.user_env.batch_create(
            ...     EnvVarBatchCreate(variables=[
            ...         EnvVarCreate(key="VAR1", value="value1"),
            ...         EnvVarCreate(key="VAR2", value="value2"),
            ...     ])
            ... )
        """
        response = await self._request(
            "POST",
            "/api/v1/users/me/env/batch",
            json=batch_data.model_dump(exclude_none=True),
        )
        return response

    # Helper methods
    @classmethod
    def _normalize_directories(cls, directories: Any) -> builtins.list[str]:
        if isinstance(directories, str):
            raw_entries = [directories]
        elif isinstance(directories, list):
            raw_entries = directories
        else:
            raw_entries = []

        normalized: builtins.list[str] = []
        seen: set[str] = set()
        for entry in raw_entries:
            if not isinstance(entry, str):
                continue
            trimmed = entry.strip()
            if not trimmed or trimmed in seen:
                continue
            seen.add(trimmed)
            normalized.append(trimmed)
        return normalized

    @classmethod
    def _normalize_dangerous_actions(cls, dangerous_actions: Any) -> dict[str, str]:
        if not isinstance(dangerous_actions, dict):
            return {}

        normalized: dict[str, str] = {}
        for raw_key, raw_policy in dangerous_actions.items():
            action = str(raw_key).strip()
            if not action:
                continue
            policy = str(raw_policy).strip().lower()
            if policy not in cls._VALID_FILESYSTEM_POLICIES:
                policy = "ask"
            normalized[action] = policy
        return normalized

    @classmethod
    def _normalize_filesystem_config_payload(cls, payload: Any) -> dict[str, Any]:
        source = payload if isinstance(payload, dict) else {}

        raw_allowed = (
            source.get("allowed_paths")
            or source.get("allowed_directories")
            or source.get("allowed_dirs")
            or source.get("allowed")
            or []
        )
        allowed_paths = cls._normalize_directories(raw_allowed)
        read_only = coerce_bool_value(source.get("read_only", False), default=False)
        unrestricted = coerce_bool_value(
            source.get("unrestricted", source.get("allow_all_paths", source.get("disable_path_restrictions", False))),
            default=False,
        )
        if unrestricted:
            allowed_paths = []

        dangerous_actions = cls._normalize_dangerous_actions(source.get("dangerous_actions"))
        return {
            "allowed_paths": allowed_paths,
            "read_only": read_only,
            "unrestricted": unrestricted,
            "dangerous_actions": dangerous_actions,
        }

    async def set_filesystem_config(self, config: dict[str, Any]) -> EnvVar:
        """
        Set canonical filesystem contract using FILESYSTEM_CONFIG.

        Args:
            config: Filesystem config payload

        Returns:
            EnvVar
        """
        normalized = self._normalize_filesystem_config_payload(config)
        env_var = EnvVarCreate(
            key=self._FILESYSTEM_CONFIG_KEY,
            value=json.dumps(normalized),
            is_secret=False,
            description="Filesystem tool access policy (FILESYSTEM_CONFIG)",
        )

        try:
            return await self.create(env_var)
        except Exception as e:
            if "409" in str(e) or "exists" in str(e).lower():
                update_var = EnvVarUpdate(value=json.dumps(normalized))
                return await self.update(self._FILESYSTEM_CONFIG_KEY, update_var)
            raise

    async def get_filesystem_config(self) -> dict[str, Any]:
        """
        Get canonical filesystem contract from FILESYSTEM_CONFIG.

        Falls back to deprecated FILESYSTEM_ALLOWED_DIRECTORIES when needed.
        """
        raw_config_value: str | None = None
        try:
            env_var = await self.get(self._FILESYSTEM_CONFIG_KEY)
            raw_config_value = env_var.value
        except Exception as e:
            if "404" not in str(e):
                raise

        if isinstance(raw_config_value, str) and raw_config_value.strip():
            try:
                parsed = json.loads(raw_config_value)
                return self._normalize_filesystem_config_payload(parsed)
            except Exception:
                pass

        try:
            legacy_env_var = await self.get(self._FILESYSTEM_ALLOWED_DIRECTORIES_KEY)
            legacy_paths = parse_legacy_allowed_directories(legacy_env_var.value)
            return self._normalize_filesystem_config_payload({"allowed_paths": legacy_paths})
        except Exception as e:
            if "404" in str(e):
                return self._normalize_filesystem_config_payload({})
            raise

    async def set_filesystem_allowed_dirs(self, directories: builtins.list[str]) -> EnvVar:
        """
        Set filesystem allowed directories (helper).

        NOTE:
            This helper writes FILESYSTEM_CONFIG (canonical key).

        Args:
            directories: List of directory paths

        Returns:
            EnvVar

        Example:
            >>> await client.user_env.set_filesystem_allowed_dirs([
            ...     "/home/user/projects",
            ...     "/tmp"
            ... ])
        """
        current = await self.get_filesystem_config()
        updated = dict(current)
        updated["allowed_paths"] = self._normalize_directories(directories)
        # Legacy helper semantics imply restricted mode.
        updated["unrestricted"] = False
        return await self.set_filesystem_config(updated)

    async def get_filesystem_allowed_dirs(self) -> builtins.list[str]:
        """
        Get filesystem allowed directories (helper).

        Returns:
            List of directory paths
        """
        config = await self.get_filesystem_config()
        return self._normalize_directories(config.get("allowed_paths", []))
