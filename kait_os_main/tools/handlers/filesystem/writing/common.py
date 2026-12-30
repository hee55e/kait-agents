"""Filesystem writing 공통 유틸."""

from __future__ import annotations

import difflib
import logging
from typing import Any

from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.utils.text_truncation import truncate_text_middle

from ..core.errors import FS_VALIDATION_FAILED

logger = logging.getLogger(__name__)


MAX_DIFF_CHARS = 1500
MAX_PREVIEW_LINES = 20
DEFAULT_CONTEXT_LINES = 3
MAX_MUTATION_REASON_CHARS = 1000
MISSING_MUTATION_REASON = object()


def get_validator():
    """Lazy load CodeValidator to avoid circular imports."""
    try:
        from .code_validator import get_code_validator

        return get_code_validator()
    except ImportError:
        logger.debug("CodeValidator not available")
        return None


def validate_content(content: str, filepath: str, skip_validation: bool = False) -> dict[str, Any] | None:
    """Validate content based on file extension."""
    if skip_validation:
        return None
    validator = get_validator()
    if not validator:
        return None

    try:
        result = validator.validate(content, filepath=filepath)
        if result.get("checked") or result.get("warnings"):
            return result  # Preserve explicit parser-unavailable advisories; never invent a pass.
    except Exception as e:
        logger.debug("Validation error: %s", e)
    return None


def normalize_mutation_reason(value: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Normalize optional write/edit provenance before any filesystem mutation."""
    if value is MISSING_MUTATION_REASON:
        return None, None

    detail: dict[str, Any] = {
        "field": "reason",
        "max_chars": MAX_MUTATION_REASON_CHARS,
    }
    if not isinstance(value, str):
        detail["expected"] = "non-empty string"
        return None, {
            "error": "reason must be a non-empty string when provided.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": detail,
        }
    if len(value) > MAX_MUTATION_REASON_CHARS:
        detail["reason_chars"] = len(value)
        return None, {
            "error": f"reason exceeds max_chars ({MAX_MUTATION_REASON_CHARS}).",
            "error_code": FS_VALIDATION_FAILED,
            "detail": detail,
        }

    reason = value.strip()
    if not reason:
        detail["expected"] = "non-empty string"
        return None, {
            "error": "reason must be a non-empty string when provided.",
            "error_code": FS_VALIDATION_FAILED,
            "detail": detail,
        }
    return reason, None


def get_emitter_from_context(context: dict[str, Any] | None = None) -> StateEmitter:
    """컨텍스트에서 StateEmitter 생성."""
    if context:
        logger.info("[Writing] Context keys: %s, user_id: %s", list(context.keys()), context.get("user_id"))
    else:
        logger.warning("[Writing] No context provided to get_emitter_from_context")

    if context is None:
        return StateEmitter(global_channel=get_global_channel())

    return StateEmitter(
        sse_callback=context.get("sse_callback"),
        global_channel=get_global_channel(),
        user_id=context.get("user_id"),
        execution_id=context.get("execution_id"),
    )


def format_snippet(lines: list[tuple[int, str]]) -> str:
    """Format selected lines as a cat -n style snippet without hiding content.

    The caller owns snippet scope by choosing the line window. Once those lines
    are selected, this formatter must not perform a second character-level
    truncation that can hide the actual edited line or split code context.
    """
    if not lines:
        return ""

    lines.sort(key=lambda x: x[0])
    max_line_width = len(str(lines[-1][0])) if lines else 1
    return "\n".join(f"{str(num).rjust(max_line_width + 2)}| {line}" for num, line in lines)


def generate_unified_diff(
    original: str,
    modified: str,
    filepath: str,
    context_lines: int = DEFAULT_CONTEXT_LINES,
    max_chars: int | None = None,
) -> str:
    """Generate a canonical unified diff.

    Canonical diff payloads must not be truncated: a line replacement is only
    meaningful when both the '-' and '+' sides survive intact. Pass max_chars
    only for non-canonical previews such as fuzzy-match hints.
    """
    original_lines = original.splitlines(keepends=True)
    modified_lines = modified.splitlines(keepends=True)

    diff = difflib.unified_diff(
        original_lines,
        modified_lines,
        fromfile=f"a/{filepath}",
        tofile=f"b/{filepath}",
        n=context_lines,
    )
    diff_text = "".join(diff)

    if not diff_text:
        return ""
    if max_chars is not None and max_chars > 0 and len(diff_text) > max_chars:
        return truncate_text_middle(diff_text, max_chars=max_chars)

    return diff_text


__all__ = [
    "DEFAULT_CONTEXT_LINES",
    "MAX_MUTATION_REASON_CHARS",
    "MAX_PREVIEW_LINES",
    "MISSING_MUTATION_REASON",
    "format_snippet",
    "generate_unified_diff",
    "get_emitter_from_context",
    "normalize_mutation_reason",
    "validate_content",
]
