from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.core.world_direct import get_world_service
from kait_os_main.core.world_direct.output import project_world_tool_result_public_payload

from .contract import normalize_world_params, validate_world_action_fields


async def world(params: Mapping[str, Any] | None = None, context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    normalized = normalize_world_params(params)
    validation_error = validate_world_action_fields(normalized)
    if validation_error is not None:
        return prune_null_values(project_world_tool_result_public_payload(validation_error, options=normalized.get("options")))
    result = await get_world_service().dispatch(normalized, context=dict(context or {}))
    return prune_null_values(project_world_tool_result_public_payload(result, options=normalized.get("options")))
