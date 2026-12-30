"""Literal user-data paths inside public tool results.

Some public results carry caller data verbatim at a fixed path, today the browser
``evaluate`` value at ``result.payload.result``.  That data is not envelope
metadata: null, ``[]`` and ``{}`` are values, long text is not a leaked blob, and
another owner (``services/browser/evaluate_script.py``) already bounded its
size with explicit truncation metadata.  Projection layers
(``tool_result_normalizer`` for UTCP/MCP, ``tool_result_presentation`` for the
compact card) ask this module instead of re-deciding per layer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping


def holds_preserved_literal(value: object, path: tuple[str, ...], preserve_value_paths: Iterable[tuple[str, ...]]) -> bool:
    """True when ``value`` at ``path`` is, or still contains, a literal-value path."""

    for preserved in preserve_value_paths:
        if preserved[: len(path)] != path:
            continue
        current = value
        for part in preserved[len(path):]:
            if not isinstance(current, dict) or part not in current:
                break
            current = current[part]
        else:
            return True
    return False


def sanitize_literal_value_payload(value: object) -> object:
    """Visible-surface cleanup for literal data without base64 guessing.

    Keeps data-URL and explicit blob-field omission, control-character cleanup and
    credential redaction; ordinary long text (link text, prose, hashes) stays.
    """

    # Local import: payload_sanitizer -> tool_result_summary -> tool_result_normalizer.
    from kait_os_main.core.common.payload_sanitizer import redact_sensitive_payload, sanitize_multimodal_payload

    return redact_sensitive_payload(sanitize_multimodal_payload(value, preserve_semantic_text=True))


def is_browser_evaluate_result_envelope(value: object) -> bool:
    return isinstance(value, Mapping) and str(value.get("kind") or "").strip().lower() == "evaluate"


def browser_evaluate_literal_mapping(source: Mapping[str, object]) -> Mapping[str, object] | None:
    """The evaluate value itself when it is a mapping (data, never card fields)."""

    result = source.get("result")
    if not is_browser_evaluate_result_envelope(result) or not isinstance(result, Mapping):
        return None
    payload = result.get("payload")
    literal = payload.get("result") if isinstance(payload, Mapping) else None
    return literal if isinstance(literal, Mapping) else None


__all__ = [
    "browser_evaluate_literal_mapping",
    "holds_preserved_literal",
    "is_browser_evaluate_result_envelope",
    "sanitize_literal_value_payload",
]
