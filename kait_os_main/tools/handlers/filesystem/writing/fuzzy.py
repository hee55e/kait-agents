"""Filesystem editing fuzzy-match helpers."""

from __future__ import annotations

import difflib

from .common import generate_unified_diff


def find_all_match_positions(content: str, search_text: str) -> list[int]:
    """Find all line numbers where search_text starts."""
    positions = []
    start = 0
    while True:
        pos = content.find(search_text, start)
        if pos == -1:
            break
        line_num = content[:pos].count("\n") + 1
        positions.append(line_num)
        start = pos + 1
    return positions


def normalize_whitespace(text: str) -> str:
    """Normalize whitespace for fuzzy comparison."""
    return " ".join(text.split())


def fuzzy_find_best_match(content: str, search_text: str) -> tuple[str | None, float, int, int]:
    """
    Look for the best approximate match of search_text within content.
    Returns: (matched_text_segment, confidence_score, start_index, end_index)
    """
    _ = normalize_whitespace(search_text)  # reserved for future tuning
    if len(search_text) < 5:
        return None, 0.0, -1, -1

    matcher = difflib.SequenceMatcher(None, content, search_text, autojunk=False)
    match = matcher.find_longest_match(0, len(content), 0, len(search_text))
    if match.size == 0:
        return None, 0.0, -1, -1

    start_guess = max(0, match.a - match.b)
    end_guess = min(len(content), start_guess + len(search_text) + 50)
    candidate = content[start_guess:end_guess]
    ratio = difflib.SequenceMatcher(None, candidate, search_text).ratio()
    if ratio <= 0.6:
        return None, 0.0, -1, -1

    matches = matcher.get_matching_blocks()
    if not matches:
        return None, 0.0, -1, -1

    valid_matches = [m for m in matches if m.size > 2]
    if not valid_matches:
        valid_matches = matches

    first_m = valid_matches[0]
    last_m = valid_matches[-1]
    c_start = max(0, first_m.a - first_m.b)
    missing_suffix_len = len(search_text) - (last_m.b + last_m.size)
    c_end = min(len(content), last_m.a + last_m.size + missing_suffix_len)

    final_candidate = content[c_start:c_end]
    final_ratio = difflib.SequenceMatcher(None, final_candidate, search_text).ratio()
    return final_candidate, final_ratio, c_start, c_end


def find_header_text_suggestion(content: str, search_text: str, max_suggestions: int = 1) -> str:
    """Find a cheap same-header context suggestion without fuzzy matching."""
    lines = content.split("\n")
    search_lines = search_text.split("\n")
    if not search_lines:
        return ""

    first_line = search_lines[0].strip()
    if len(first_line) < 5:
        return ""

    suggestions = []
    for i, line in enumerate(lines):
        if first_line[:20] in line:
            start = max(0, i - 1)
            end = min(len(lines), i + len(search_lines) + 1)
            context = "\n".join(f"  {j + 1}| {lines[j]}" for j in range(start, end))
            suggestions.append(f"Near line {i + 1} (header match):\n{context}")
            if len(suggestions) >= max_suggestions:
                break

    return "\n\n".join(suggestions)


def find_similar_text(content: str, search_text: str, max_suggestions: int = 1) -> str:
    """Find similar text in content for suggestion when exact match fails."""
    best_candidate, conf, _, _ = fuzzy_find_best_match(content, search_text)
    if best_candidate and conf > 0.5:
        diff = generate_unified_diff(search_text, best_candidate, "suggestion", context_lines=1, max_chars=400)
        return f"Found similar block (Confidence: {conf:.0%}):\n{diff}"

    return find_header_text_suggestion(content, search_text, max_suggestions=max_suggestions)


__all__ = [
    "find_all_match_positions",
    "find_header_text_suggestion",
    "find_similar_text",
    "fuzzy_find_best_match",
]
