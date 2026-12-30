from __future__ import annotations

from enum import Enum
from typing import Any, Protocol


class UserEnvServicePort(Protocol):
    async def get_encrypted_env(self, db: Any, user_id: Any, key: str) -> str | None: ...

    async def get_env(self, db: Any, user_id: Any, key: str, default: str | None = None) -> str | None: ...

    async def get_env_values(self, db: Any, user_id: Any, keys: list[str]) -> dict[str, Any]: ...


class ToolPermissionServicePort(Protocol):
    def check_permission(
        self,
        user_id: Any,
        ai_instance_id: Any,
        tool_name: str,
        category: str | None = None,
    ) -> Any: ...

    async def resolve_tool_policy(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any],
        manual: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class RequestExecutionLogPort(Protocol):
    def set_limits(self, *, max_log_summary_length: int | None = None) -> None: ...


PermissionLevelEnumPort = type[Enum]
ToolPermissionErrorTypePort = type[PermissionError]

