"""Access modes and ``request_access`` proposals for Computer Use.

``COMPUTER_USE_CONFIG.access_mode`` decides what a session may reach:

* ``open`` (the default): every app outside the mandatory categories is
  listed, observed and controlled; ``request_access`` is a no-op there. This
  is ordinary computer use: the session is visible, the owner can stop it, and
  the mandatory categories and category tiers still apply.
* ``grant``: only apps the owner granted to this session are listed as
  windows, observed or controlled. The AI proposes apps with
  ``request_access``; the shared Tool Gate asks the owner (``ask`` by default)
  and the approval fingerprint covers the whole proposal. Opt in when the
  owner wants per-app approval.

Mandatory categories and the category tier ceilings apply in both modes;
``open`` only waives the grant. A Connector Profile can only make the mode
stricter (``grant`` beats ``open``).

A proposal is a list of entries copied verbatim from ``list_apps`` (never a
free-text name): :data:`ACCESS_ENTRY_FIELDS`. The handler measures each app
again when the call runs and grants only an entry that is still identical, so
what the owner approved is exactly what is granted.

This module imports nothing outside ``kait_os_main.contracts``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .errors import ComputerUseContractError, ComputerUseErrorCode

# Declared order is the display order of any choice built from it.
COMPUTER_USE_ACCESS_MODES: tuple[str, ...] = ("grant", "open")
DEFAULT_ACCESS_MODE = "open"
# A stored value outside the vocabulary reads as this (fail closed).
ACCESS_MODE_FALLBACK = "grant"
# Least to most restrictive (Connector Profile ranking follows this).
ACCESS_MODE_RANK = {"open": 0, "grant": 1}

# One request_access entry: the list_apps fields that say what is granted.
# ``image_path`` is absent for a package-only identity (no executable path).
ACCESS_ENTRY_FIELDS: tuple[str, ...] = (
    "app_ref", "display_name", "image_path", "category", "tier", "has_launch_args",
)
ACCESS_ENTRY_REQUIRED = frozenset({"app_ref", "display_name", "category", "tier", "has_launch_args"})
MAX_ACCESS_ENTRIES = 16
MAX_ACCESS_REASON_CHARS = 500
# Tier names an entry may carry (deny-tier apps are never listed, so an entry
# naming deny is refused when it runs; the syntax check stays closed).
_ENTRY_TIERS = frozenset({"deny", "read", "click", "full"})


def normalize_access_mode(value: object) -> str:
    """The access mode a value means; anything else is ``grant``."""
    normalized = value.strip().casefold() if isinstance(value, str) else ""
    return normalized if normalized in ACCESS_MODE_RANK else ACCESS_MODE_FALLBACK


def _invalid(message: str, *, field_name: str = "apps") -> ComputerUseContractError:
    return ComputerUseContractError(ComputerUseErrorCode.INVALID_INPUT, message, field_name=field_name)


def _text(value: object, *, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise _invalid(f"apps[].{name} must be the non-empty value list_apps returned")
    if len(value) > maximum or any(ord(char) < 32 for char in value):
        raise _invalid(f"apps[].{name} exceeds its safe bound")
    return value


@dataclass(frozen=True, slots=True)
class ComputerUseAccessEntry:
    """One app a ``request_access`` call proposes, exactly as ``list_apps`` listed it."""

    app_ref: str
    display_name: str
    category: str
    tier: str
    has_launch_args: bool
    image_path: str | None = None

    @classmethod
    def from_mapping(cls, value: object) -> "ComputerUseAccessEntry":
        if not isinstance(value, Mapping):
            raise _invalid("apps must contain list_apps entries (objects), never names")
        keys = set(value)
        unexpected = sorted(keys - set(ACCESS_ENTRY_FIELDS))
        missing = sorted(ACCESS_ENTRY_REQUIRED - keys)
        if unexpected or missing:
            raise ComputerUseContractError(
                ComputerUseErrorCode.INVALID_INPUT,
                "Each apps entry has exactly the list_apps fields app_ref, display_name, "
                "image_path (when listed), category, tier and has_launch_args.",
                field_name="apps",
                details={"unsupported_fields": unexpected, "missing_fields": missing},
            )
        tier = value["tier"]
        if tier not in _ENTRY_TIERS:
            raise _invalid("apps[].tier must be deny, read, click or full")
        if not isinstance(value["has_launch_args"], bool):
            raise _invalid("apps[].has_launch_args must be a boolean")
        image_path = value.get("image_path")
        return cls(
            app_ref=_text(value["app_ref"], name="app_ref", maximum=256),
            display_name=_text(value["display_name"], name="display_name", maximum=300),
            category=_text(value["category"], name="category", maximum=80),
            tier=tier,
            has_launch_args=value["has_launch_args"],
            image_path=None if image_path is None else _text(image_path, name="image_path", maximum=32_767),
        )

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "app_ref": self.app_ref,
            "display_name": self.display_name,
            "category": self.category,
            "tier": self.tier,
            "has_launch_args": self.has_launch_args,
        }
        if self.image_path is not None:
            payload["image_path"] = self.image_path
        return {key: payload[key] for key in ACCESS_ENTRY_FIELDS if key in payload}


def parse_access_entries(value: object) -> tuple[ComputerUseAccessEntry, ...]:
    """A request_access ``apps`` value: 1..16 distinct list_apps entries."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise _invalid("apps must be an array of list_apps entries")
    if not 1 <= len(value) <= MAX_ACCESS_ENTRIES:
        raise _invalid(f"apps requires 1..{MAX_ACCESS_ENTRIES} entries")
    entries = tuple(
        item if isinstance(item, ComputerUseAccessEntry) else ComputerUseAccessEntry.from_mapping(item)
        for item in value
    )
    if len({entry.app_ref for entry in entries}) != len(entries):
        raise _invalid("apps must not name the same app_ref twice")
    return entries


def validate_access_reason(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid("reason must be a non-empty string", field_name="reason")
    if len(value) > MAX_ACCESS_REASON_CHARS or any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise _invalid("reason exceeds its safe bound", field_name="reason")
    return value


__all__ = [
    "ACCESS_ENTRY_FIELDS",
    "ACCESS_ENTRY_REQUIRED",
    "ACCESS_MODE_FALLBACK",
    "ACCESS_MODE_RANK",
    "COMPUTER_USE_ACCESS_MODES",
    "ComputerUseAccessEntry",
    "DEFAULT_ACCESS_MODE",
    "MAX_ACCESS_ENTRIES",
    "MAX_ACCESS_REASON_CHARS",
    "normalize_access_mode",
    "parse_access_entries",
    "validate_access_reason",
]
