from __future__ import annotations

from collections.abc import Mapping

from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.core.generate_direct import get_generate_service
from kait_os_main.core.generate_direct.output import project_generate_tool_result_public_payload

from .contract import CONTEXT_FIELDS, normalize_generate_params, validate_generate_action_fields


def _extract_generate_context(params: Mapping[str, object]) -> dict[str, str]:
    extracted: dict[str, str] = {}
    for key in CONTEXT_FIELDS:
        value = params.get(key)
        if value in (None, ""):
            continue
        normalized = str(value).strip()
        if normalized:
            extracted[key] = normalized
    return extracted


async def generate(params: Mapping[str, object] | None = None, context: Mapping[str, object] | None = None) -> dict[str, object]:
    normalized = normalize_generate_params(params)
    validation_error = validate_generate_action_fields(normalized)
    if validation_error is not None:
        return prune_null_values(project_generate_tool_result_public_payload(validation_error, options=normalized.get("options")))
    runtime_context = dict(context or {})
    for key, value in _extract_generate_context(normalized).items():
        runtime_context.setdefault(key, value)
    result = await get_generate_service().dispatch(normalized, context=runtime_context)
    return prune_null_values(project_generate_tool_result_public_payload(result, options=normalized.get("options")))
