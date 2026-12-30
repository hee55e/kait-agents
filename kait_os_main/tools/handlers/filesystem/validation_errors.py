"""Shared validation-error builders for public filesystem tool surfaces."""

from __future__ import annotations

from typing import Any

from .contracts.envelope import error_envelope
from .core.errors import FS_VALIDATION_FAILED


def validation_error_payload(
    *,
    message: str,
    detail: dict[str, Any],
    hint: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": message,
        "error_code": FS_VALIDATION_FAILED,
        "detail": detail,
    }
    if hint:
        payload["hint"] = hint
    return payload


def validation_error_envelope(
    *,
    started_at: float,
    trace_id: str | None,
    message: str,
    detail: dict[str, Any],
    hint: str | None = None,
) -> dict[str, Any]:
    return error_envelope(
        FS_VALIDATION_FAILED,
        message,
        started_at=started_at,
        data=detail,
        detail=detail,
        hint=hint,
        trace_id=trace_id,
    )
