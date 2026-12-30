from __future__ import annotations

from typing import Any

from kait_os_main.schemas.conversation import ConversationTurnRequest


def resolve_ai_instance_name_for_persistence(
    *,
    ai_instance: Any,
    request: ConversationTurnRequest,
) -> str:
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    metadata_name = metadata.get("ai_instance_name")
    if isinstance(metadata_name, str) and metadata_name.strip():
        return metadata_name.strip()

    instance_dict = getattr(ai_instance, "__dict__", None)
    if isinstance(instance_dict, dict):
        dict_name = instance_dict.get("name")
        if isinstance(dict_name, str) and dict_name.strip():
            return dict_name.strip()

    try:
        from sqlalchemy import inspect as sa_inspect

        state = sa_inspect(ai_instance)
        state_dict = getattr(state, "dict", None)
        if isinstance(state_dict, dict):
            state_name = state_dict.get("name")
            if isinstance(state_name, str) and state_name.strip():
                return state_name.strip()
    except Exception:
        pass

    return "AI"
