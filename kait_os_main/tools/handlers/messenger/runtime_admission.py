"""State-preserving runtime admission for the public Messenger action facade.

A running backend can still own a pre-action-surface Messenger singleton and
Discord Gateway adapter. Replacing those objects would split live listener
callbacks and task state. This module grafts only the fresh public-action
methods onto the existing owner objects.
"""

from __future__ import annotations

import inspect
import threading
from dataclasses import dataclass
from types import MethodType
from typing import Any

from kait_os_main.services.connector_handlers.messenger.registry import get_adapter_registry
from kait_os_main.services.connector_handlers.messenger_handler import get_messenger_handler
from kait_os_main.services.connector_handlers.messenger_handler_parts.flows.public_action_receipts import (
    MessengerPublicActionReceiptMixin,
)
from kait_os_main.services.connector_handlers.messenger_handler_parts.flows.public_action_state import (
    MessengerPublicActionStateMixin,
)
from kait_os_main.services.connector_handlers.messenger_handler_parts.flows.public_actions import (
    MessengerPublicActionMixin,
)

_RUNTIME_ADMISSION_VERSION = "messenger-public-action-v1"
_RUNTIME_ADMISSION_MARKER = "_kait_public_action_admission_version"
_PUBLIC_MIXINS = (
    MessengerPublicActionMixin,
    MessengerPublicActionReceiptMixin,
    MessengerPublicActionStateMixin,
)
_DETERMINISTIC_DISCORD_ERRORS = {
    "Bot token is required",
    "chat_id is required",
    "message_id is required",
    "emoji is required",
}
_ADMISSION_LOCK = threading.RLock()


@dataclass(frozen=True)
class _RuntimeMessengerCapabilities:
    outbound_send: bool = False
    pin: bool = False
    reaction_add: bool = False


def _graft_public_handler_methods(handler: Any) -> None:
    target_class = handler.__class__
    for mixin in _PUBLIC_MIXINS:
        for name, descriptor in mixin.__dict__.items():
            if name.startswith("__"):
                continue
            if not isinstance(descriptor, (staticmethod, classmethod)) and not callable(descriptor):
                continue
            setattr(target_class, name, inspect.getattr_static(mixin, name))


def _normalize_discord_action_result(result: Any) -> Any:
    if not isinstance(result, dict) or bool(result.get("success")):
        return result
    if "outcome_uncertain" in result:
        return result
    error = str(result.get("error") or "").strip()
    if error in _DETERMINISTIC_DISCORD_ERRORS or error.startswith("HTTP "):
        return result
    return {**result, "outcome_uncertain": True}


def _wrap_discord_action_result(adapter: Any, method_name: str) -> None:
    original = getattr(adapter, method_name, None)
    if not callable(original):
        return

    async def _wrapped(_self: Any, *args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        return _normalize_discord_action_result(result)

    setattr(adapter, method_name, MethodType(_wrapped, adapter))


def _upgrade_adapter_instance(adapter: Any, *, platform: str) -> None:
    if getattr(adapter, _RUNTIME_ADMISSION_MARKER, None) == _RUNTIME_ADMISSION_VERSION:
        return

    original_capabilities = getattr(adapter, "interaction_capabilities", None)

    def _interaction_capabilities(_self: Any) -> _RuntimeMessengerCapabilities:
        current = original_capabilities() if callable(original_capabilities) else None
        return _RuntimeMessengerCapabilities(
            outbound_send=bool(getattr(current, "outbound_send", False)) or platform == "discord",
            pin=bool(getattr(current, "pin", False)),
            reaction_add=bool(getattr(current, "reaction_add", False)),
        )

    adapter.interaction_capabilities = MethodType(_interaction_capabilities, adapter)
    if platform == "discord":
        for method_name in ("send_response", "set_message_pin", "add_message_reaction"):
            _wrap_discord_action_result(adapter, method_name)
    setattr(adapter, _RUNTIME_ADMISSION_MARKER, _RUNTIME_ADMISSION_VERSION)


def _upgrade_registered_adapters() -> None:
    registry = get_adapter_registry()
    for platform in registry.list_types():
        adapter = registry.get_adapter(platform)
        _upgrade_adapter_instance(adapter, platform=str(platform).strip().lower())


def get_runtime_messenger_handler() -> Any:
    """Return the canonical singleton after a state-preserving public upgrade."""

    with _ADMISSION_LOCK:
        handler = get_messenger_handler()
        _graft_public_handler_methods(handler)
        _upgrade_registered_adapters()
        return handler


__all__ = ["get_runtime_messenger_handler"]
