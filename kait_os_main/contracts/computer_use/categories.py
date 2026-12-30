"""App categories, the mandatory set and tier resolution for Computer Use.

A host implementation measures facts about an app or window and names its
categories (the Windows classifier lives with the Windows host platform). This
module is the one owner of what a category *means* for control; it never sees
an operating-system string.

* Mandatory categories (``MANDATORY_APP_CATEGORIES``) are never controllable:
  not listed, not observed, no input, in every access mode. No setting relaxes
  them.
* Four categories take their tier from ``COMPUTER_USE_CONFIG``
  (``CONFIGURABLE_CATEGORY_TIERS``: field name and default). The default is
  ``full`` for every one of them: standard computer use means seeing the
  screen, clicking coordinates and typing, and a tier is the owner's opt-in
  restriction knob, not a permission the agent must earn per app. A Connector
  Profile can only lower them (``app_tier`` ranking).
* ``unknown_provenance`` (an unsigned executable in a user-writable place)
  follows the terminal tier. ``unresolved`` (the host could not finish
  measuring the app or window) is ``deny``: a mandatory category cannot be
  ruled out, so nothing is listed, observed or sent.
* An app with no category is ``full``.

Tiers are ``COMPUTER_USE_APP_TIERS`` (deny < read < click < full). A target's
tier is the lowest tier among all of its categories: the strictest signal
wins. Keyboard input (typed keys, key chords, modifiers, a UIA value set) into
a command surface - a place where typed keys can run a command - is judged by
the lower of that tier and the terminal tier.

Required tiers come from two places and both must pass:

* ``required_tier_for_request``: the action's ``ACTION_TRAITS.required_tier``,
  raised to ``full`` for modifiers or a non-left button on a click-tier action;
  a ``sequence`` is judged child by child.
* ``input_event_required_tier``: every compiled visible input event, including
  what the session already holds (a click tier cannot press while a key or
  button is held, and a move or wheel while anything is held is a drag). An
  unknown event requires ``full``.

This module imports nothing outside ``kait_os_main.contracts``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Iterable, Mapping

from .actions import ACTION_TRAITS, COMPUTER_USE_APP_TIERS, COMPUTER_USE_TIERS
from .models import ComputerUseAction, ComputerUseActionRequest


class ComputerUseAppCategory(str, Enum):
    # Mandatory: never controllable.
    SECURE_SURFACE = "secure_surface"
    WINDOWS_SECURITY = "windows_security"
    PASSWORD_MANAGER = "password_manager"
    AGENT_CONTROL = "agent_control"
    # Configurable tiers.
    TERMINAL = "terminal"
    IDE = "ide"
    BROWSER = "browser"
    SYSTEM_SETTINGS = "system_settings"
    # Derived tiers.
    UNKNOWN_PROVENANCE = "unknown_provenance"
    UNRESOLVED = "unresolved"


COMPUTER_USE_APP_CATEGORY_NAMES = frozenset(item.value for item in ComputerUseAppCategory)

MANDATORY_APP_CATEGORIES = frozenset(
    {
        ComputerUseAppCategory.SECURE_SURFACE.value,
        ComputerUseAppCategory.WINDOWS_SECURITY.value,
        ComputerUseAppCategory.PASSWORD_MANAGER.value,
        ComputerUseAppCategory.AGENT_CONTROL.value,
    }
)
UNRESOLVED_APP_CATEGORY = ComputerUseAppCategory.UNRESOLVED.value

# KAIT Studio puts this into every document title (kait_studio/index.html and
# kait_studio/src/bootstrap/studioDocumentTitle.ts; a contract test keeps them
# equal). A host that finds it in a window's caption names that window
# ``agent_control``: a browser showing Studio is KAIT's own control UI, where
# the AI could press its own approval buttons. It is the same on every boot,
# and forging it elsewhere only makes that window refuse control.
# U+25C6 BLACK DIAMOND, a space, then KAIT.
KAIT_CONTROL_TITLE_MARKER = "◆ KAIT"

# category -> (COMPUTER_USE_CONFIG field, default tier). Declared order is the
# settings order end to end (config descriptor, Studio).
CONFIGURABLE_CATEGORY_TIERS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        ComputerUseAppCategory.BROWSER.value: ("browser_tier", "full"),
        ComputerUseAppCategory.IDE.value: ("ide_tier", "full"),
        ComputerUseAppCategory.TERMINAL.value: ("terminal_tier", "full"),
        ComputerUseAppCategory.SYSTEM_SETTINGS.value: ("system_settings_tier", "full"),
    }
)
CATEGORY_TIER_FIELDS: tuple[str, ...] = tuple(field for field, _ in CONFIGURABLE_CATEGORY_TIERS.values())
CATEGORY_TIER_FIELD_DEFAULTS: Mapping[str, str] = MappingProxyType(
    {field: default for field, default in CONFIGURABLE_CATEGORY_TIERS.values()}
)
# A stored tier outside the vocabulary reads as this (fail closed).
CATEGORY_TIER_FALLBACK = "deny"
# Categories whose tier is another category's configured tier.
_FOLLOWS: Mapping[str, str] = MappingProxyType(
    {ComputerUseAppCategory.UNKNOWN_PROVENANCE.value: ComputerUseAppCategory.TERMINAL.value}
)
# Categories with a fixed tier no setting changes.
_FIXED: Mapping[str, str] = MappingProxyType({UNRESOLVED_APP_CATEGORY: "deny"})
UNCATEGORIZED_TIER = "full"

# Actions whose effect is typed keys (or a UIA value set, the same thing as far
# as a command line is concerned): judged by the keyboard tier.
COMPUTER_USE_KEYBOARD_ACTIONS = frozenset(
    {
        ComputerUseAction.TYPE,
        ComputerUseAction.KEYPRESS,
        ComputerUseAction.HOTKEY,
        ComputerUseAction.KEY_DOWN,
        ComputerUseAction.HOLD_KEY,
        ComputerUseAction.SET_VALUE,
    }
)

_RANK = {tier: index for index, tier in enumerate(COMPUTER_USE_APP_TIERS)}
_REQUIRED_RANK = {"none": -1, **{tier: _RANK[tier] for tier in COMPUTER_USE_TIERS if tier != "none"}}
_CLICK_TIER_ACTIONS = frozenset(
    action for action, traits in ACTION_TRAITS.items() if traits.required_tier == "click"
)


def normalize_tier(value: object) -> str:
    """A granted tier; anything outside the vocabulary is ``deny``."""
    normalized = value.strip().casefold() if isinstance(value, str) else ""
    return normalized if normalized in _RANK else CATEGORY_TIER_FALLBACK


def highest_required_tier(*tiers: str) -> str:
    known = [tier if tier in _REQUIRED_RANK else "full" for tier in tiers]
    return max(known, key=_REQUIRED_RANK.__getitem__, default="none")


def tier_allows(granted: str, required: str) -> bool:
    """True when ``granted`` (an app tier) covers ``required`` (an action tier)."""
    if required == "none":
        return True
    need = _REQUIRED_RANK.get(required, _RANK["full"])
    return _RANK[normalize_tier(granted)] >= need


def category_tier(category: str, configured: Mapping[str, object] | None) -> str:
    """The tier one category grants under ``configured`` (field -> tier).

    ``configured`` None means no policy snapshot: no configurable category is
    granted anything. A category name this contract does not know is a host
    bug and is ``deny``.
    """
    if category in MANDATORY_APP_CATEGORIES:
        return "deny"
    if category in _FIXED:
        return _FIXED[category]
    base = _FOLLOWS.get(category, category)
    if base in CONFIGURABLE_CATEGORY_TIERS:
        if configured is None:
            return CATEGORY_TIER_FALLBACK
        field, _default = CONFIGURABLE_CATEGORY_TIERS[base]
        return normalize_tier(configured.get(field))
    return "deny"


def category_tier_field(category: str | None) -> str | None:
    """The ``COMPUTER_USE_CONFIG`` field that sets this category's tier, if any."""
    base = _FOLLOWS.get(str(category), category)
    entry = CONFIGURABLE_CATEGORY_TIERS.get(str(base))
    return entry[0] if entry is not None else None


def limiting_category(
    categories: Iterable[str],
    configured: Mapping[str, object] | None,
) -> tuple[str | None, str]:
    """(category that sets the tier, tier); ``(None, "full")`` for no category."""
    chosen: tuple[str | None, str] = (None, UNCATEGORIZED_TIER)
    for category in sorted(set(categories)):
        tier = category_tier(category, configured)
        if chosen[0] is None or _RANK[tier] < _RANK[chosen[1]]:
            chosen = (category, tier)
    return chosen


def effective_tier(categories: Iterable[str], configured: Mapping[str, object] | None) -> str:
    return limiting_category(categories, configured)[1]


def mandatory_category(categories: Iterable[str]) -> str | None:
    matched = sorted(set(categories) & MANDATORY_APP_CATEGORIES)
    return matched[0] if matched else None


@dataclass(frozen=True, slots=True)
class ComputerUseTierGrant:
    """What one target allows: pointer events and keyboard events separately.

    ``*_category`` names the category that set that tier (None: no category).
    """

    pointer: str
    keyboard: str
    pointer_category: str | None = None
    keyboard_category: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "pointer", normalize_tier(self.pointer))
        object.__setattr__(self, "keyboard", normalize_tier(self.keyboard))

    def for_input(self, *, keyboard: bool) -> tuple[str, str | None]:
        if keyboard:
            return self.keyboard, self.keyboard_category
        return self.pointer, self.pointer_category


def tier_grant(
    categories: Iterable[str],
    configured: Mapping[str, object] | None,
    *,
    command_surface: bool = False,
) -> ComputerUseTierGrant:
    category, tier = limiting_category(categories, configured)
    keyboard_category, keyboard = category, tier
    if command_surface:
        terminal = category_tier(ComputerUseAppCategory.TERMINAL.value, configured)
        if _RANK[terminal] < _RANK[keyboard]:
            keyboard_category, keyboard = ComputerUseAppCategory.TERMINAL.value, terminal
    return ComputerUseTierGrant(
        pointer=tier,
        keyboard=keyboard,
        pointer_category=category,
        keyboard_category=keyboard_category,
    )


def request_uses_keyboard(request: ComputerUseActionRequest) -> bool:
    """Typed keys, key chords, a UIA value set, or any modifier key."""
    return request.action in COMPUTER_USE_KEYBOARD_ACTIONS or bool(request.modifiers)


def required_tier_for_request(request: ComputerUseActionRequest) -> str:
    """The tier one request needs; a sequence needs the highest of its children."""
    action = request.action
    traits = ACTION_TRAITS.get(action)
    if traits is None:
        return "full"
    if action is ComputerUseAction.SEQUENCE:
        return highest_required_tier(*(required_tier_for_request(step) for step in request.steps))
    required = traits.required_tier
    if action in _CLICK_TIER_ACTIONS:
        # Click tier is the plain left pointer: modifiers turn it into a chord
        # and the other buttons paste or open menus.
        if request.modifiers:
            return "full"
        if request.mouse_button not in (None, "left"):
            return "full"
    return required


def input_event_required_tier(
    event: str,
    *,
    device: str | None = None,
    button: str | None = None,
    holding_keys: bool = False,
    holding_buttons: bool = False,
) -> str:
    """The tier one compiled visible input event needs.

    ``event`` is ``move``, ``down``, ``up``, ``wheel`` or ``wait``; ``device``
    is ``mouse``, ``key`` or ``unicode``; ``holding_*`` is what the session
    holds just before this event (earlier calls included).
    """
    holding = holding_keys or holding_buttons
    if event == "up":
        return "none"
    if event == "wait":
        return "read"
    if event in {"move", "wheel"}:
        return "full" if holding else "click"
    if event == "down":
        if device == "mouse" and button == "left" and not holding:
            return "click"
        return "full"
    return "full"


def input_event_uses_keyboard(device: str | None) -> bool:
    return device in {"key", "unicode"}


__all__ = [
    "CATEGORY_TIER_FALLBACK",
    "CATEGORY_TIER_FIELDS",
    "CATEGORY_TIER_FIELD_DEFAULTS",
    "COMPUTER_USE_APP_CATEGORY_NAMES",
    "COMPUTER_USE_KEYBOARD_ACTIONS",
    "CONFIGURABLE_CATEGORY_TIERS",
    "KAIT_CONTROL_TITLE_MARKER",
    "MANDATORY_APP_CATEGORIES",
    "UNCATEGORIZED_TIER",
    "UNRESOLVED_APP_CATEGORY",
    "ComputerUseAppCategory",
    "ComputerUseTierGrant",
    "category_tier",
    "category_tier_field",
    "effective_tier",
    "highest_required_tier",
    "input_event_required_tier",
    "input_event_uses_keyboard",
    "limiting_category",
    "mandatory_category",
    "normalize_tier",
    "request_uses_keyboard",
    "required_tier_for_request",
    "tier_allows",
    "tier_grant",
]
