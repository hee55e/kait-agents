from __future__ import annotations

from typing import Any

from kait_os_main.schemas.context import ContextPart

_APPLY_SIGNATURE_TEMPLATES: dict[str, list[str]] = {
    "basic": ["processor", "pipeline_state"],
    "pipeline_only": ["pipeline_state"],
    "user_aware": ["processor", "pipeline_state", "user_id"],
    "configurable": ["processor", "pipeline_state", "user_id", "config"],
    "history": [
        "session_id",
        "perception_config",
        "user_id",
        "ai_instance_id",
        "attachments_current",
        "pipeline_state",
    ],
}


def resolve_apply_signature_params(apply_sig: Any) -> list[str]:
    if apply_sig.type == "custom":
        return apply_sig.params or []
    if apply_sig.type == "configurable" and apply_sig.params:
        return apply_sig.params
    return _APPLY_SIGNATURE_TEMPLATES.get(apply_sig.type, ["processor", "pipeline_state"])


def tag_dispatch_strategy(result: Any, strategy: str) -> None:
    if result is None:
        return
    if isinstance(result, list):
        for item in result:
            if isinstance(item, ContextPart):
                item.metadata["dispatch_strategy"] = strategy
    elif isinstance(result, ContextPart):
        result.metadata["dispatch_strategy"] = strategy
