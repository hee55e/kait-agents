"""Single owner of what each computer_use action *is*.

``ACTION_TRAITS`` has exactly one row per :class:`ComputerUseAction`. Every
consumer that needs a fact about an action derives it from this table instead
of keeping its own hand-written list:

* request validation (fields / required, sequence children),
* connector config defaults and the shared Tool Gate (configurable vs. stop),
* the per-tool execution lock (``mutating_actions`` in ``computer_use.json``),
* the authority's stop handling and the Studio policy list.

Columns
    required_tier   Minimum app tier the target must have: ``none`` (not bound
                    to a target app: lifecycle, discovery, stop), ``read``,
                    ``click`` or ``full``. A1 enforces it; ``sequence`` is
                    checked per child there.
    stop            A stop must always work: never configurable, never behind
                    the connector ``enabled`` switch, the per-tool lock or a
                    missing policy snapshot.
    ends_session    The stop ends the session (cancel/end), so the authority
                    signals cancellation before it waits for the user lock.
    needs_observation  The request is bound to a current observation.
    sequence_child  Allowed as a ``sequence`` step.
    mutating        Changes the desktop or the session's authority (launch,
                    activation, input events, grants).
    fields/required Public request fields of the branch.
    default_policy  The shared Tool Gate's allow/ask/deny default for a
                    configurable action (``COMPUTER_USE_CONFIG``
                    ``dangerous_actions``); a stop has none (always allowed).

Derived sets (no second hand-written list anywhere)
    INPUT           Actions whose fields include ``"delivery"``: every action
                    that emits input events accepts a delivery mode, and only
                    those do. A new input action must declare ``delivery``.
    RELEASE         STOP ∩ INPUT (``release_inputs``, ``mouse_up``, ``key_up``).
    OBSERVATION_REQUIRED, MUTATION, SEQUENCE_CHILD, STOP, SESSION_END
                    The matching boolean column.
    NON_CONFIGURABLE STOP ∪ {observe}; CONFIGURABLE is the rest, in enum order.
    DEFAULT_ACTION_POLICIES Each configurable action's ``default_policy``.

App tiers: ``COMPUTER_USE_APP_TIERS`` (``deny`` < ``read`` < ``click`` <
``full``) is the one vocabulary for app/category tiers. ``required_tier`` uses
the same levels with ``none`` in place of ``deny`` ("no app bound"); Connector
Profile ranks and config enum fields derive from it.

This module imports nothing outside ``kait_os_main.contracts``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from .models import ComputerUseAction

# Least to most permissive. Declared order is the display order of any
# choice built from it (config enum fields keep this order end to end).
COMPUTER_USE_APP_TIERS: tuple[str, ...] = ("deny", "read", "click", "full")
COMPUTER_USE_TIERS: tuple[str, ...] = ("none", *COMPUTER_USE_APP_TIERS[1:])
# The shared Tool Gate's per-action choices.
COMPUTER_USE_ACTION_POLICIES: tuple[str, ...] = ("allow", "ask", "deny")


@dataclass(frozen=True, slots=True)
class ComputerUseActionTraits:
    required_tier: str
    fields: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()
    stop: bool = False
    ends_session: bool = False
    needs_observation: bool = False
    sequence_child: bool = False
    mutating: bool = False
    default_policy: str = "allow"

    def __post_init__(self) -> None:
        if self.required_tier not in COMPUTER_USE_TIERS:
            raise ValueError(f"Unknown Computer Use tier: {self.required_tier!r}")
        if not self.required <= self.fields:
            raise ValueError("Required fields must be declared fields")
        if self.ends_session and not self.stop:
            raise ValueError("Only a stop action can end the session")
        if self.stop and self.required_tier != "none":
            raise ValueError("A stop action cannot require an app tier")
        if self.default_policy not in COMPUTER_USE_ACTION_POLICIES:
            raise ValueError(f"Unknown Computer Use action policy: {self.default_policy!r}")
        if self.stop and self.default_policy != "allow":
            raise ValueError("A stop action is always allowed")


def _row(
    tier: str,
    fields: str = "",
    required: str = "",
    *,
    default_policy: str = "allow",
    **flags: bool,
) -> ComputerUseActionTraits:
    return ComputerUseActionTraits(
        required_tier=tier,
        fields=frozenset(fields.split()),
        required=frozenset(required.split()),
        default_policy=default_policy,
        **flags,
    )


# Input events are sequence children, need a current observation and mutate the
# desktop; the three release primitives are stops and need no observation.
_EVENT = {"needs_observation": True, "sequence_child": True, "mutating": True}
_RELEASE = {"stop": True, "sequence_child": True, "mutating": True}
_OBSERVED = "window_ref observation_id"

A = ComputerUseAction
ACTION_TRAITS: Mapping[ComputerUseAction, ComputerUseActionTraits] = MappingProxyType({
    # Orchestration does not hold the native tool lock; each SDK call does.
    A.RUN: _row("none", "code timeout_ms", "code"),
    A.RESET: _row("none"),
    A.START: _row("none"),
    A.STATUS: _row("none", stop=True),
    A.LIST_APPS: _row("none", "query"),
    A.LIST_WINDOWS: _row("read", "app_ref"),
    A.LAUNCH: _row("read", "app_ref executable_path start_minimized", mutating=True),
    A.ACTIVATE_WINDOW: _row("read", "window_ref", mutating=True),
    A.OBSERVE: _row("read", "window_ref query"),
    A.SCREEN: _row("read", "monitor_id"),
    A.CLICK_SCREEN: _row("click", "frame_id x y coordinate_space mouse_button click_count modifiers", "frame_id x y", mutating=True),
    A.CLICK: _row(
        "click",
        f"{_OBSERVED} element_ref mouse_button click_count x y delivery modifiers",
        **_EVENT,
    ),
    A.DOUBLE_CLICK: _row(
        "click", f"{_OBSERVED} element_ref x y delivery modifiers mouse_button", **_EVENT,
    ),
    A.RIGHT_CLICK: _row(
        "full", f"{_OBSERVED} element_ref x y delivery modifiers mouse_button", **_EVENT,
    ),
    A.TYPE: _row("full", f"{_OBSERVED} element_ref x y text text_mode delivery", "text", **_EVENT),
    A.KEYPRESS: _row("full", f"{_OBSERVED} key delivery repeat", "key", **_EVENT),
    A.HOTKEY: _row("full", f"{_OBSERVED} keys delivery repeat", "keys", **_EVENT),
    A.SCROLL: _row(
        "click",
        f"{_OBSERVED} element_ref direction amount scroll_by x y delivery modifiers",
        "direction",
        **_EVENT,
    ),
    A.DRAG: _row(
        "full",
        f"{_OBSERVED} from_x from_y to_x to_y duration_ms delivery modifiers mouse_button path",
        **_EVENT,
    ),
    A.SET_VALUE: _row(
        "full",
        f"{_OBSERVED} element_ref value delivery",
        "element_ref value",
        needs_observation=True,
        mutating=True,
    ),
    A.WAIT: _row("read", f"{_OBSERVED} duration_ms", needs_observation=True, sequence_child=True),
    A.CANCEL: _row("none", stop=True, ends_session=True),
    A.END: _row("none", stop=True, ends_session=True),
    A.MOUSE_MOVE: _row("click", f"{_OBSERVED} x y path duration_ms modifiers delivery", **_EVENT),
    A.MOUSE_MOVE_RELATIVE: _row("full", f"{_OBSERVED} dx dy delivery", "dx dy", **_EVENT),
    A.MOUSE_DOWN: _row("full", f"{_OBSERVED} x y mouse_button modifiers delivery", **_EVENT),
    A.MOUSE_UP: _row("none", "window_ref mouse_button delivery", **_RELEASE),
    A.MOUSE_HOLD: _row(
        "full",
        f"{_OBSERVED} x y mouse_button duration_ms modifiers delivery",
        "mouse_button duration_ms",
        **_EVENT,
    ),
    A.KEY_DOWN: _row("full", f"{_OBSERVED} key delivery", "key", **_EVENT),
    A.KEY_UP: _row("none", "window_ref key delivery", "key", **_RELEASE),
    A.HOLD_KEY: _row("full", f"{_OBSERVED} key keys duration_ms delivery", "duration_ms", **_EVENT),
    A.RELEASE_INPUTS: _row("none", "window_ref delivery", **_RELEASE),
    A.CURSOR_POSITION: _row("read", "window_ref"),
    # Static ceiling only; A1 checks the tier of every child and operation.
    A.SEQUENCE: _row(
        "full", f"{_OBSERVED} steps delivery", "steps", needs_observation=True, mutating=True,
    ),
    A.ZOOM: _row("read", f"{_OBSERVED} region", "region", needs_observation=True),
    # Grants apps to this session (access_mode=grant): the owner approves the
    # exact list_apps entries at the shared Tool Gate (ask by default). Not
    # bound to one target: each proposed app's tier is judged when it runs.
    A.REQUEST_ACCESS: _row("none", "apps reason", "apps", mutating=True, default_policy="ask"),
})
del A

_missing = set(ComputerUseAction) - set(ACTION_TRAITS)
if _missing:  # pragma: no cover - import-time drift guard
    raise RuntimeError(f"ACTION_TRAITS is missing actions: {sorted(a.value for a in _missing)}")


def _actions(predicate) -> frozenset[ComputerUseAction]:
    return frozenset(action for action, traits in ACTION_TRAITS.items() if predicate(traits))


def _names(actions: frozenset[ComputerUseAction]) -> frozenset[str]:
    return frozenset(action.value for action in actions)


COMPUTER_USE_ACTION_NAMES = _names(frozenset(ACTION_TRAITS))
# Actions that accept a delivery mode are the input actions.
COMPUTER_USE_INPUT_ACTIONS = _actions(lambda traits: "delivery" in traits.fields)
COMPUTER_USE_OBSERVATION_REQUIRED_ACTIONS = _actions(lambda traits: traits.needs_observation)
COMPUTER_USE_MUTATION_ACTIONS = _actions(lambda traits: traits.mutating)
COMPUTER_USE_SEQUENCE_CHILD_ACTIONS = _actions(lambda traits: traits.sequence_child)
COMPUTER_USE_STOP_ACTIONS = _actions(lambda traits: traits.stop)
COMPUTER_USE_SESSION_END_ACTIONS = _actions(lambda traits: traits.ends_session)
COMPUTER_USE_RELEASE_ACTIONS = COMPUTER_USE_STOP_ACTIONS & COMPUTER_USE_INPUT_ACTIONS
COMPUTER_USE_STOP_ACTION_NAMES = _names(COMPUTER_USE_STOP_ACTIONS)
# observe is the runtime's own freshness read: always allowed while the
# connector is enabled, never a user-facing allow/ask/deny row.
COMPUTER_USE_NON_CONFIGURABLE_ACTION_NAMES = COMPUTER_USE_STOP_ACTION_NAMES | {
    ComputerUseAction.OBSERVE.value
}
COMPUTER_USE_CONFIGURABLE_ACTION_NAMES = (
    COMPUTER_USE_ACTION_NAMES - COMPUTER_USE_NON_CONFIGURABLE_ACTION_NAMES
)
# Stable enum order for surfaces that list the configurable actions.
COMPUTER_USE_CONFIGURABLE_ACTION_ORDER: tuple[str, ...] = tuple(
    action.value
    for action in ComputerUseAction
    if action.value in COMPUTER_USE_CONFIGURABLE_ACTION_NAMES
)
# Gate defaults of the configurable actions, in that order.
COMPUTER_USE_DEFAULT_ACTION_POLICIES: Mapping[str, str] = MappingProxyType({
    action: ACTION_TRAITS[ComputerUseAction(action)].default_policy
    for action in COMPUTER_USE_CONFIGURABLE_ACTION_ORDER
})
# Code evaluation owns only its JS runtime lock; native calls serialize separately.
COMPUTER_USE_CODE_ACTION_NAMES = frozenset({ComputerUseAction.RUN.value, ComputerUseAction.RESET.value})
COMPUTER_USE_SERIALIZED_ACTION_NAMES = (
    COMPUTER_USE_ACTION_NAMES - COMPUTER_USE_STOP_ACTION_NAMES - COMPUTER_USE_CODE_ACTION_NAMES
)


__all__ = [
    "ACTION_TRAITS",
    "COMPUTER_USE_ACTION_NAMES",
    "COMPUTER_USE_CODE_ACTION_NAMES",
    "COMPUTER_USE_ACTION_POLICIES",
    "COMPUTER_USE_APP_TIERS",
    "COMPUTER_USE_CONFIGURABLE_ACTION_NAMES",
    "COMPUTER_USE_CONFIGURABLE_ACTION_ORDER",
    "COMPUTER_USE_DEFAULT_ACTION_POLICIES",
    "COMPUTER_USE_INPUT_ACTIONS",
    "COMPUTER_USE_MUTATION_ACTIONS",
    "COMPUTER_USE_NON_CONFIGURABLE_ACTION_NAMES",
    "COMPUTER_USE_OBSERVATION_REQUIRED_ACTIONS",
    "COMPUTER_USE_RELEASE_ACTIONS",
    "COMPUTER_USE_SEQUENCE_CHILD_ACTIONS",
    "COMPUTER_USE_SERIALIZED_ACTION_NAMES",
    "COMPUTER_USE_SESSION_END_ACTIONS",
    "COMPUTER_USE_STOP_ACTIONS",
    "COMPUTER_USE_STOP_ACTION_NAMES",
    "COMPUTER_USE_TIERS",
    "ComputerUseActionTraits",
]
