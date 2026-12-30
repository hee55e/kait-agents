from __future__ import annotations

from collections.abc import Mapping

from ._helpers import require_provider
from .keys import NATIVE_CONNECTOR_POLICY_RESOLVER


async def resolve_native_connector_tool_policy(
    *,
    tool_name: str,
    tool_args: dict[str, object],
    context: dict[str, object],
    manual: Mapping[str, object] | None = None,
) -> dict[str, object]:
    provider = require_provider(NATIVE_CONNECTOR_POLICY_RESOLVER)
    return await provider(
        tool_name=tool_name,
        tool_args=tool_args,
        context=context,
        manual=manual,
    )
