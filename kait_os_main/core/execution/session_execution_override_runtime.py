"""Invocation-local application of a session's execution override.

The session override (model connection, reasoning effort) is applied to a copy
of the processor for one turn only. The persisted ``ProcessorUnit`` row is never
mutated, and the resolved connection (which may carry a credential reference) is
never written into execution storage: only the opaque ``model_id`` travels in
server-owned pipeline state and is resolved again at setup time.
"""

from __future__ import annotations

import copy
from typing import Any
from uuid import UUID

from kait_os_main.services.llm.managed_custom_connection import MANAGED_CONNECTION_KEY

# Keys that describe which connection / credential a processor talks to. When a
# session selects a different model connection, every one of these is replaced
# together so a stale credential from the previous provider cannot leak into
# the new one.
_CONNECTION_KEYS = (
    "provider",
    "model",
    "model_override",
    "base_url",
    "api_base",
    "api_key",
    "api_key_env",
    "auth_mode",
    "auth_method",
    "oauth_profile_id",
    "oauth_profile",
    "oauth_account_policy",
    MANAGED_CONNECTION_KEY,
)


class SessionExecutionOverrideRuntimeError(RuntimeError):
    """Stable, input-free failure when a session override cannot be applied."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _owner_uuid(processor: Any, pipeline_state: dict[str, Any] | None) -> UUID | None:
    candidates: list[Any] = []
    if isinstance(pipeline_state, dict):
        candidates.append(pipeline_state.get("user_id"))
    candidates.append(getattr(processor, "user_id", None))
    config = getattr(processor, "config", None)
    if isinstance(config, dict):
        candidates.append(config.get("runtime_user_id"))
    for candidate in candidates:
        if candidate in (None, ""):
            continue
        try:
            return candidate if isinstance(candidate, UUID) else UUID(str(candidate))
        except (TypeError, ValueError):
            continue
    return None


def _apply_effort(config: dict[str, Any], effort: str) -> None:
    reasoning = dict(config.get("reasoning")) if isinstance(config.get("reasoning"), dict) else {}
    reasoning["effort"] = effort
    if effort == "none":
        reasoning["enabled"] = False
        reasoning["show_reasoning"] = False
    else:
        reasoning["enabled"] = True
        reasoning["show_reasoning"] = True
    config["reasoning"] = reasoning
    # A flat legacy key would otherwise win over nothing: keep it aligned.
    if "reasoning_effort" in config:
        config["reasoning_effort"] = effort


async def apply_session_execution_override_to_processor(
    processor: Any,
    override: Any,
    *,
    pipeline_state: dict[str, Any] | None = None,
) -> Any:
    """Return an invocation-local processor copy with the session override applied."""

    if not isinstance(override, dict) or not override:
        return processor
    model_id = override.get("model_id")
    effort = override.get("effort")
    if not model_id and not effort:
        return processor

    config = copy.deepcopy(getattr(processor, "config", None) or {})
    if model_id:
        owner = _owner_uuid(processor, pipeline_state)
        if owner is None:
            raise SessionExecutionOverrideRuntimeError("session_model_override_owner_unavailable")
        from kait_os_main.services.execution.auxiliary_models import (
            AuxiliaryModelError,
            resolve_model_connection,
        )

        try:
            connection = await resolve_model_connection(user_id=owner, model_id=str(model_id))
        except AuxiliaryModelError as exc:
            raise SessionExecutionOverrideRuntimeError(
                f"session_model_override_unavailable:{exc.code}"
            ) from exc
        for key in _CONNECTION_KEYS:
            config.pop(key, None)
        config.update(connection)
        config["model"] = connection.get("model")
        config["provider"] = connection.get("provider")
    if effort:
        _apply_effort(config, str(effort))

    adapted = copy.copy(processor)
    adapted.config = config
    return adapted


__all__ = [
    "SessionExecutionOverrideRuntimeError",
    "apply_session_execution_override_to_processor",
]
