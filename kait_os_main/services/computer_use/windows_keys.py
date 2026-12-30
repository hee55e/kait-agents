"""Windows key chords for Computer Use: names and scan codes -> chord kind.

The single Windows owner of which keys are the Windows key and which chords
reach the shell or the secure attention path (it replaces the two forbidden-key
tables that lived in the request validator and the visible input emitter). It
only classifies (``contracts/computer_use/keys.py`` kinds); whether a kind may
be sent is the neutral policy's decision.

Closed list of system combinations the owner can open
(``allow_system_key_combos``): Alt+Tab, Alt+Shift+Tab, Alt+Esc, Alt+F4,
Win+D, Win+Tab, Win+Up/Down/Left/Right. Never: the Windows key alone, any
other Windows-key chord (Win+R, Win+X, Win+V, Win+H, Win+G, Win+Alt+R,
Win+Ctrl+Shift+B, ...), Ctrl+Esc, Ctrl+Shift+Esc, any other Alt+Tab/Esc/F4
variant, and Ctrl+Alt+Del (SAS).

Two entry points share one rule table:

* :func:`classify_key_names` - a request's key names (``+`` separated or a
  list), a *complete* chord: the Windows key with no other key is "alone".
* :func:`classify_scan_codes` - the scan codes the visible input runtime holds
  at one key Down (earlier calls included), a *partial* chord: modifiers only
  are still pending, and the runtime decides "alone" when the Windows key is
  released (``runtime_adapters/visible_input.py``
  ``assert_operation_key_chords``).

Key names also leave through here: :func:`emitter_key_name` for the visible
emitter's (RGX) table and :func:`driver_key_name` for the Cua driver, so the
neutral ``primary``/``meta`` never reach either unresolved. The driver gets
only its documented vocabulary (return, tab, escape, the arrows, space,
delete, home, end, pageup, pagedown, f1-f12, one letter or digit, and the
modifiers ctrl/shift/alt/win), each name translated to exactly the key this
module judged; any other name has no driver name (fail closed: a spelling the
driver might read as another key never reaches it).

Scan codes are physical positions; the shell reads virtual keys. A letter's
identity from its scan code is therefore only trusted when the layout maps it
to that letter (``vk_of``); otherwise it is an unnamed key, which keeps a
Windows-key chord outside the closed list.
"""

from __future__ import annotations

from typing import Callable, Iterable

from kait_os_main.contracts.computer_use.keys import ComputerUseKeyChord, ComputerUseKeyChordKind

_K = ComputerUseKeyChordKind
MODIFIERS = frozenset({"ctrl", "alt", "shift", "win"})

# Casefolded names (and the neutral ``primary``/``meta``) -> identity.
_NAME_IDENTITY: dict[str, str] = {
    **dict.fromkeys(
        ("ctrl", "control", "lctrl", "rctrl", "ctrlleft", "ctrlright", "control_l", "control_r",
         "lcontrol", "rcontrol", "primary"),
        "ctrl",
    ),
    **dict.fromkeys(
        ("alt", "lalt", "ralt", "altleft", "altright", "alt_l", "alt_r", "menu", "lmenu", "rmenu",
         "altgr", "alt_gr"),
        "alt",
    ),
    **dict.fromkeys(
        ("shift", "lshift", "rshift", "shiftleft", "shiftright", "shift_l", "shift_r"),
        "shift",
    ),
    **dict.fromkeys(
        ("win", "windows", "lwin", "rwin", "winleft", "winright", "super", "super_l", "super_r",
         "meta", "meta_l", "meta_r", "cmd", "command", "os"),
        "win",
    ),
    "tab": "tab",
    "esc": "esc",
    "escape": "esc",
    "f4": "f4",
    "d": "d",
    **{name: "up" for name in ("up", "arrowup", "arrow_up")},
    **{name: "down" for name in ("down", "arrowdown", "arrow_down")},
    **{name: "left" for name in ("left", "arrowleft", "arrow_left")},
    **{name: "right" for name in ("right", "arrowright", "arrow_right")},
    # Delete and the keypad Delete (Decimal with Num Lock off) both make SAS.
    **dict.fromkeys(("delete", "del", "decimal", "kp_decimal", "numpad_decimal", "kp_delete"), "delete"),
}

# Names the visible emitter resolves to RGX key names (the neutral modifiers
# and every Windows-key spelling; the RGX table knows only win/winleft/winright).
_EMITTER_NAMES: dict[str, str] = {
    "primary": "ctrl",
    **dict.fromkeys(
        ("win", "windows", "lwin", "winleft", "super", "super_l", "meta", "meta_l", "cmd", "command", "os"),
        "winleft",
    ),
    **dict.fromkeys(("rwin", "winright", "super_r", "meta_r"), "winright"),
}

# Scan code (extended keys 0xE0xx) -> identity. Letters need their layout
# check (see module docstring).
WINDOWS_KEY_SCAN_CODES = frozenset({0xE05B, 0xE05C})
_SCAN_IDENTITY: dict[int, str] = {
    0x1D: "ctrl", 0xE01D: "ctrl",
    0x38: "alt", 0xE038: "alt",
    0x2A: "shift", 0x36: "shift",
    0xE05B: "win", 0xE05C: "win",
    0x0F: "tab",
    0x01: "esc",
    0x3E: "f4",
    0xE048: "up", 0xE050: "down", 0xE04B: "left", 0xE04D: "right",
    0xE053: "delete", 0x53: "delete",
}
# Letters identified only when the layout maps the scan code to this VK.
_SCAN_LETTERS: dict[int, tuple[str, int]] = {0x20: ("d", 0x44)}

_WIN_OPENABLE = frozenset({"d", "tab", "up", "down", "left", "right"})
_ALT_OPENABLE = frozenset(
    {
        frozenset({"alt", "tab"}),
        frozenset({"alt", "shift", "tab"}),
        frozenset({"alt", "esc"}),
        frozenset({"alt", "f4"}),
    }
)
_ALT_SYSTEM_KEYS = frozenset({"tab", "esc", "f4"})
_ORDER = ("ctrl", "alt", "shift", "win")


def emitter_key_name(name: str) -> str:
    """The RGX key name for a neutral/Windows-key spelling (else unchanged)."""
    normalized = name.strip().casefold()
    return _EMITTER_NAMES.get(normalized, normalized)


# The Cua driver's documented non-modifier keys (press_key / hotkey), with
# the spellings KAIT accepts for each.
_DRIVER_KEYS: dict[str, str] = {
    **dict.fromkeys(("return", "enter"), "return"),
    "tab": "tab",
    **dict.fromkeys(("escape", "esc"), "escape"),
    **{name: "up" for name in ("up", "arrowup", "arrow_up")},
    **{name: "down" for name in ("down", "arrowdown", "arrow_down")},
    **{name: "left" for name in ("left", "arrowleft", "arrow_left")},
    **{name: "right" for name in ("right", "arrowright", "arrow_right")},
    **dict.fromkeys(("space", "spacebar"), "space"),
    **dict.fromkeys(("delete", "del"), "delete"),
    "home": "home",
    "end": "end",
    **dict.fromkeys(("pageup", "page_up", "pgup", "prior"), "pageup"),
    **dict.fromkeys(("pagedown", "page_down", "pgdn", "next"), "pagedown"),
    **{f"f{number}": f"f{number}" for number in range(1, 13)},
}
# Every modifier spelling judged above, as the driver's modifier name. AltGr
# is not Alt on the layouts that have it: it has no driver name.
_DRIVER_MODIFIERS: dict[str, str] = {
    name: identity
    for name, identity in _NAME_IDENTITY.items()
    if identity in MODIFIERS and name not in {"altgr", "alt_gr"}
}
_DRIVER_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def driver_key_name(name: str) -> str | None:
    """The Cua driver's name for one key name, or None when it has none.

    Closed vocabulary (see the module docstring): a name outside it is never
    passed through, so the caller refuses the request before the driver call.
    """
    normalized = str(name).strip().casefold()
    if normalized in _DRIVER_MODIFIERS:
        return _DRIVER_MODIFIERS[normalized]
    if normalized in _DRIVER_KEYS:
        return _DRIVER_KEYS[normalized]
    if len(normalized) == 1 and normalized in _DRIVER_CHARACTERS:
        return normalized
    return None


def is_windows_key_name(name: str) -> bool:
    return _NAME_IDENTITY.get(name.strip().casefold()) == "win"


def _label(identities: frozenset[str], others: tuple[str, ...]) -> str:
    mods = [name for name in _ORDER if name in identities]
    mains = sorted(identities - MODIFIERS) + sorted(others)
    return "+".join([*mods, *mains]) or "none"


def _classify(identities: frozenset[str], others: tuple[str, ...], *, complete: bool) -> ComputerUseKeyChord:
    label = _label(identities, others)
    mods = identities & MODIFIERS
    mains = identities - MODIFIERS
    if "ctrl" in mods and "alt" in mods and "delete" in mains:
        return ComputerUseKeyChord(_K.SAS, label)
    if "win" in mods:
        if not mains and not others:
            # The Windows key acts when it is released with nothing else
            # pressed. A partial chord (a Down of the visible runtime) is still
            # pending; the runtime judges the release.
            return ComputerUseKeyChord(_K.PROTECTED if complete else _K.NORMAL, label)
        if mods == {"win"} and not others and len(mains) == 1 and mains <= _WIN_OPENABLE:
            return ComputerUseKeyChord(_K.SYSTEM_COMBO, label)
        return ComputerUseKeyChord(_K.PROTECTED, label)
    if "ctrl" in mods and "esc" in mains:
        return ComputerUseKeyChord(_K.PROTECTED, label)
    if "alt" in mods and mains & _ALT_SYSTEM_KEYS:
        if not others and identities in _ALT_OPENABLE:
            return ComputerUseKeyChord(_K.SYSTEM_COMBO, label)
        return ComputerUseKeyChord(_K.PROTECTED, label)
    return ComputerUseKeyChord(_K.NORMAL, label)


def classify_key_names(names: Iterable[str]) -> ComputerUseKeyChord:
    """One complete chord of key names (a request's keys pressed together)."""
    identities: set[str] = set()
    others: list[str] = []
    for raw in names:
        for part in str(raw).split("+"):
            name = part.strip().casefold()
            if not name:
                continue
            identity = _NAME_IDENTITY.get(name)
            if identity is None:
                others.append(name)
            else:
                identities.add(identity)
    return _classify(frozenset(identities), tuple(dict.fromkeys(others)), complete=True)


def classify_scan_codes(
    codes: Iterable[int],
    *,
    vk_of: Callable[[int], int] | None = None,
) -> ComputerUseKeyChord:
    """The chord of the scan codes held right after one key Down (partial)."""
    identities: set[str] = set()
    others: list[str] = []
    for code in codes:
        identity = _SCAN_IDENTITY.get(code)
        if identity is None and code in _SCAN_LETTERS:
            letter, vk = _SCAN_LETTERS[code]
            try:
                identity = letter if vk_of is not None and int(vk_of(code)) == vk else None
            except Exception:
                identity = None
        if identity is None:
            others.append(f"0x{code:x}")
        else:
            identities.add(identity)
    return _classify(frozenset(identities), tuple(sorted(set(others))), complete=False)


def is_modifier_scan_code(code: int) -> bool:
    return _SCAN_IDENTITY.get(code) in MODIFIERS


__all__ = [
    "MODIFIERS",
    "WINDOWS_KEY_SCAN_CODES",
    "classify_key_names",
    "classify_scan_codes",
    "driver_key_name",
    "emitter_key_name",
    "is_modifier_scan_code",
    "is_windows_key_name",
]
