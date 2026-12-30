import difflib
from typing import Any

from .registry import _get_session_artifacts, _normalize_identifier


def _fuzzy_find_best_match(session_id: str, identifier: str) -> tuple[str | None, bool]:
    """Find best matching artifact identifier using fuzzy logic."""
    artifacts = _get_session_artifacts(session_id)
    existing_ids = list(artifacts.keys())

    if identifier in existing_ids:
        return identifier, False

    # 1. Check normalization difference
    normalized = _normalize_identifier(identifier)
    if normalized in existing_ids:
        return normalized, True

    # 2. Fuzzy match (high confidence only)
    matches = difflib.get_close_matches(identifier, existing_ids, n=1, cutoff=0.8)
    if matches:
        return matches[0], True

    return None, False


def _apply_patch(content: str, search: str, replace: str) -> tuple[str, bool, str]:
    """Apply simple search/replace patch."""
    if not content:
        return "", False, "Empty content"

    if search in content:
        # Check uniqueness to prevent accident
        if content.count(search) > 1:
            return (
                content,
                False,
                f"Search text is ambiguous (found {content.count(search)} times). Please include more surrounding context to check uniqueness.",
            )
        return content.replace(search, replace, 1), True, "Applied exact match."

    return content, False, "Search text not found."


def _calculate_diff_info(old_text: str, new_text: str) -> dict[str, Any]:
    """Calculate compact line-change statistics without duplicating source text."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            removed += i2 - i1
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "insert":
            added += j2 - j1

    return {"stats": {"added": added, "removed": removed}}
