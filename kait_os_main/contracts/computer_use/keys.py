"""Key chords for Computer Use: what a chord *is* and whether it may be sent.

The host platform names the kind of every key chord (Windows:
``services/computer_use/windows_keys.py``); this module owns what a kind
means and imports nothing outside ``kait_os_main.contracts``:

* ``normal``        an ordinary chord; sent like any key (the app tier still
                    decides whether keys may reach the target at all);
* ``system_combo``  a system key combination on the host's closed list that
                    the owner can open with ``COMPUTER_USE_CONFIG.
                    allow_system_key_combos`` (default off);
* ``protected``     a system key combination no setting opens (on Windows:
                    the Windows key alone, every Windows-key chord outside the
                    closed list, Ctrl+Esc, Ctrl+Shift+Esc);
* ``sas``           the secure attention sequence (Ctrl+Alt+Del): never.

Key names are free-form here; the request validator only checks their
syntax. ``meta`` and ``primary`` are neutral modifier names the host resolves
(``primary`` is Ctrl on Windows and Linux and Command on macOS; ``meta`` is
the Windows key on Windows).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .models import ComputerUseAction, ComputerUseActionRequest


class ComputerUseKeyChordKind(str, Enum):
    NORMAL = "normal"
    SYSTEM_COMBO = "system_combo"
    PROTECTED = "protected"
    SAS = "sas"


@dataclass(frozen=True, slots=True)
class ComputerUseKeyChord:
    """One classified chord; ``label`` is the host's canonical name for it."""

    kind: ComputerUseKeyChordKind
    label: str


# Public modifier names a pointer action accepts (validator and the UTCP enum
# derive from this). ``meta``/``primary`` are resolved by the host platform.
COMPUTER_USE_MODIFIER_NAMES: tuple[str, ...] = (
    "ctrl", "control", "alt", "shift", "lctrl", "rctrl", "lalt", "ralt", "lshift", "rshift",
    "meta", "primary",
)

# Actions whose request presses keys together (a release presses nothing).
_CHORD_KEY_ACTIONS = frozenset(
    {
        ComputerUseAction.KEYPRESS,
        ComputerUseAction.HOTKEY,
        ComputerUseAction.KEY_DOWN,
        ComputerUseAction.HOLD_KEY,
    }
)


def key_chord_allowed(kind: ComputerUseKeyChordKind | str, allow_system_key_combos: bool) -> bool:
    """The one decision: normal yes, system_combo only when the owner allowed
    it, protected and sas never. An unknown kind is refused."""
    try:
        normalized = ComputerUseKeyChordKind(kind)
    except ValueError:
        return False
    if normalized is ComputerUseKeyChordKind.NORMAL:
        return True
    if normalized is ComputerUseKeyChordKind.SYSTEM_COMBO:
        return allow_system_key_combos is True
    return False


def request_key_chords(request: ComputerUseActionRequest) -> tuple[tuple[str, ...], ...]:
    """The key-name groups one request presses together (``+`` splits a name).

    A ``sequence`` has none of its own: its children are judged one by one.
    A pointer action with modifiers presses those modifiers; key_down presses
    one key that stays held, so the Windows key alone (which only acts when it
    is released) is judged as a complete chord here.
    """
    if request.action in _CHORD_KEY_ACTIONS:
        names = request.keys or ((request.key,) if request.key else ())
        parts = tuple(
            part.strip()
            for name in names
            for part in str(name).split("+")
            if part.strip()
        )
        return (parts,) if parts else ()
    if request.modifiers:
        return (tuple(str(name).strip() for name in request.modifiers),)
    return ()


__all__ = [
    "COMPUTER_USE_MODIFIER_NAMES",
    "ComputerUseKeyChord",
    "ComputerUseKeyChordKind",
    "key_chord_allowed",
    "request_key_chords",
]
