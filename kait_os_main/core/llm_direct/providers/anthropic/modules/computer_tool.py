"""Anthropic computer-use tool configuration normalization.

This module owns only the Anthropic ``computer`` tool definition shape so the
larger provider config mixin does not accumulate display-dimension branching.
"""

from __future__ import annotations

from typing import Any, Callable

ANTHROPIC_COMPUTER_DEFAULT_DISPLAY_WIDTH_PX = 1024
ANTHROPIC_COMPUTER_DEFAULT_DISPLAY_HEIGHT_PX = 768


class AnthropicComputerToolConfigError(ValueError):
    """Raised when an Anthropic computer-use tool config cannot be normalized."""


def _first_config_value(raw_config: dict[str, Any], *keys: str) -> tuple[str | None, Any]:
    for key in keys:
        if key in raw_config:
            return key, raw_config.get(key)
    return None, None


def _coerce_int(raw_value: Any) -> int | None:
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return None
        try:
            return int(stripped, 10)
        except ValueError:
            return None
    return None


def _normalize_display_dimension(
    raw_config: dict[str, Any],
    *,
    canonical_key: str,
    legacy_key: str,
    default_value: int,
) -> int:
    source_key, raw_value = _first_config_value(raw_config, canonical_key, legacy_key)
    if raw_value is None or raw_value == "":
        return default_value

    parsed = _coerce_int(raw_value)
    if parsed is None:
        raise AnthropicComputerToolConfigError(
            f"Anthropic computer tool {canonical_key} must be a positive integer."
        )
    if parsed <= 0:
        # UI numeric fields often serialize an unset dimension as 0. Normalize that
        # unconfigured state to the documented 1024x768 example/default instead of
        # emitting an API-breaking non-positive value.
        if parsed == 0:
            return default_value
        raise AnthropicComputerToolConfigError(
            f"Anthropic computer tool {canonical_key} must be a positive integer."
        )
    return parsed


def _normalize_display_number(raw_value: Any) -> int | None:
    parsed = _coerce_int(raw_value)
    if parsed is None or parsed < 0:
        return None
    return parsed


def normalize_anthropic_computer_tool_definition(
    raw_config: Any,
    *,
    tool_type: str,
    latest_tool_type: str,
    coerce_bool_flag: Callable[[Any], bool | None],
) -> dict[str, Any] | None:
    """Normalize an Anthropic ``computer`` tool definition.

    Anthropic's computer-use schema requires positive ``display_width_px`` and
    ``display_height_px``. KAIT treats missing/blank/zero dimensions as an
    unconfigured viewport and resolves them to the docs' 1024x768 example so an
    enabled processor does not fail before the agent loop can start.
    """

    if not isinstance(raw_config, dict):
        return None

    display_width = _normalize_display_dimension(
        raw_config,
        canonical_key="display_width_px",
        legacy_key="display_width",
        default_value=ANTHROPIC_COMPUTER_DEFAULT_DISPLAY_WIDTH_PX,
    )
    display_height = _normalize_display_dimension(
        raw_config,
        canonical_key="display_height_px",
        legacy_key="display_height",
        default_value=ANTHROPIC_COMPUTER_DEFAULT_DISPLAY_HEIGHT_PX,
    )

    normalized: dict[str, Any] = {
        "type": tool_type,
        "name": "computer",
        "display_width_px": display_width,
        "display_height_px": display_height,
    }

    display_number = _normalize_display_number(raw_config.get("display_number"))
    if display_number is not None:
        normalized["display_number"] = display_number

    enable_zoom = coerce_bool_flag(raw_config.get("enable_zoom"))
    if enable_zoom:
        if tool_type != latest_tool_type:
            raise AnthropicComputerToolConfigError(
                "Anthropic computer tool enable_zoom requires computer_20251124-compatible models."
            )
        normalized["enable_zoom"] = True

    return normalized
