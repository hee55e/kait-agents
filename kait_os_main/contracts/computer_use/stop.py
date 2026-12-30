"""The one rule that makes a request an exact Computer Use stop.

A stop (``status``, ``cancel``, ``end``, ``release_inputs``, ``mouse_up``,
``key_up``) only ends or releases the caller's own session. The connector gate
allows it before reading the policy store, and the executor approval gate
admits it past every policy layer (only the process capability profile still
bounds it). Because that admission skips approval, it is exact:

* the action is the canonical ``action`` argument spelled exactly as a stop:
  no case, space or hyphen variant, and never a dotted tool-name suffix;
* the arguments carry no ``request``/``_adaptive_kwargs`` wrapper, which the
  native invoker would unpack into other arguments;
* a caller-supplied tool name, when given, is the manual's own name;
* the manual is bound to the native computer_use handler and carries no
  execution path of its own (``code``/``implementation``/``handler``/
  ``dispatcher`` on the manual or its provider), so a user-authored tool that
  copies the name or metadata never qualifies.

It lives in contracts so both owners use it without crossing layers: the
connector config gate (services) and the approval policy (core).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

from .actions import COMPUTER_USE_STOP_ACTION_NAMES

COMPUTER_USE_TOOL_NAME = "computer_use"
COMPUTER_USE_CONNECTOR_ID = "native-computer-use"
# (module, function) of the native handler that performs the stops.
COMPUTER_USE_STOP_HANDLER = ("tools.handlers.computer_use.windows_native.manager", "computer_use")
# Argument envelopes the native invoker unpacks into the call's arguments.
STOP_ARGUMENT_WRAPPERS = frozenset({"request", "_adaptive_kwargs"})
# Keys that give a manual (or its provider) an execution path of its own.
_OWN_EXECUTION_KEYS = ("code", "implementation", "handler", "dispatcher")


def exact_stop_action(
    tool_name: str | None,
    tool_args: Mapping[str, object] | None,
    *,
    stop_actions: Collection[str],
    tool_names: Collection[str],
) -> str | None:
    """The stop named by exactly these arguments, else None (never raises)."""
    if tool_name is not None and str(tool_name).strip().lower() not in tool_names:
        return None
    if not isinstance(tool_args, Mapping) or any(key in tool_args for key in STOP_ARGUMENT_WRAPPERS):
        return None
    action = tool_args.get("action")
    return action if isinstance(action, str) and action in stop_actions else None


def is_native_stop_handler_manual(
    manual: Mapping[str, object] | None,
    *,
    connector_id: str,
    tool_names: Collection[str],
    handler: tuple[str, str],
) -> bool:
    """Whether this manual is the connector's own native stop handler."""
    if not isinstance(manual, Mapping) or any(key in manual for key in _OWN_EXECUTION_KEYS):
        return False
    metadata = manual.get("metadata")
    if not isinstance(metadata, Mapping) or str(metadata.get("connector_id") or "").strip() != connector_id:
        return False
    provider = manual.get("tool_provider")
    if not isinstance(provider, Mapping) or any(key in provider for key in _OWN_EXECUTION_KEYS):
        return False
    module, function = handler
    return (
        str(provider.get("provider_type") or "").strip().lower() == "native"
        and str(provider.get("module") or "").strip() == module
        and str(provider.get("function") or "").strip() == function
        and str(manual.get("name") or "").strip().lower() in tool_names
    )


def resolve_native_stop_action(
    *,
    tool_name: str | None,
    tool_args: Mapping[str, object] | None,
    manual: Mapping[str, object] | None,
    connector_id: str,
    tool_names: Collection[str],
    handler: tuple[str, str],
    stop_actions: Collection[str],
) -> str | None:
    """Exact stop action of this request against one connector's stop identity."""
    if not isinstance(manual, Mapping) or not is_native_stop_handler_manual(
        manual, connector_id=connector_id, tool_names=tool_names, handler=handler,
    ):
        return None
    manual_name = str(manual.get("name") or "").strip().lower()
    if tool_name is not None and str(tool_name).strip().lower() != manual_name:
        return None
    return exact_stop_action(manual_name, tool_args, stop_actions=stop_actions, tool_names=tool_names)


def resolve_computer_use_stop_action(
    *,
    tool_name: str | None,
    tool_args: Mapping[str, object] | None,
    manual: Mapping[str, object] | None,
) -> str | None:
    """Exact Computer Use stop action of this request, else None (never raises)."""
    return resolve_native_stop_action(
        tool_name=tool_name,
        tool_args=tool_args,
        manual=manual,
        connector_id=COMPUTER_USE_CONNECTOR_ID,
        tool_names=(COMPUTER_USE_TOOL_NAME,),
        handler=COMPUTER_USE_STOP_HANDLER,
        stop_actions=COMPUTER_USE_STOP_ACTION_NAMES,
    )


__all__ = [
    "COMPUTER_USE_CONNECTOR_ID",
    "COMPUTER_USE_STOP_HANDLER",
    "COMPUTER_USE_TOOL_NAME",
    "STOP_ARGUMENT_WRAPPERS",
    "exact_stop_action",
    "is_native_stop_handler_manual",
    "resolve_computer_use_stop_action",
    "resolve_native_stop_action",
]
