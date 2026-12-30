"""AI Manager's narrow public token settings; runtime resolution stays with compaction."""
from __future__ import annotations

from typing import Any

from kait_os_main.core.common.session_compaction_budget import SessionCompactionBudgetManager
from kait_os_main.core.common.session_compaction_config import (
    VALID_OVERFLOW_RECOVERY_MODES,
    resolve_overflow_recovery_mode,
)

TOKEN_FIELDS = ("overflow_recovery_mode", "input_token_limit")


def normalize_token_setting(field: str, value: Any) -> str | int:
    if field == "overflow_recovery_mode" and isinstance(value, str):
        mode = value.strip().lower()
        if mode in VALID_OVERFLOW_RECOVERY_MODES:
            return mode
    if field == "input_token_limit" and type(value) is int and value > 0:
        return value
    raise ValueError(f"Invalid {field}: expected " + (
        ", ".join(VALID_OVERFLOW_RECOVERY_MODES)
        if field == "overflow_recovery_mode" else "a positive integer"
    ))


def token_settings_projection(config: dict[str, Any]) -> dict[str, Any]:
    """Safe canonical root settings and effective *processor* policy (not request budget)."""
    stored: dict[str, Any] = {}
    for field in TOKEN_FIELDS:
        try:
            value = config.get(field)
            canonical = normalize_token_setting(field, value)
            if canonical == value:
                stored[field] = canonical
        except ValueError:
            pass
    effective: dict[str, Any] = {"overflow_recovery_mode": resolve_overflow_recovery_mode(config)}
    try:
        effective["input_token_limit"] = SessionCompactionBudgetManager().resolve_input_token_limit(config)
    except (AttributeError, OverflowError, ValueError):
        # Malformed legacy settings cannot be certified as effective.
        effective["input_token_limit"] = None
    return {"stored": stored, "effective": effective}
