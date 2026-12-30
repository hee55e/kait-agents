"""Single owner of "unsafe code point" rules for names and untrusted display text.

Unsafe code points are the ones that make a string render or compare differently
from what a reader sees: control characters, bidirectional overrides/isolates,
zero-width and other invisible format characters, surrogates, private-use
characters, and the Unicode line/paragraph separators. Archive member names
reject them (``core.common.archive_policy``); text supplied by an untrusted
publisher is shown only after ``strip_unsafe_text`` removes them; diagnostics
that must say exactly what was rejected (a hostile member name or JSON key) use
``escape_unsafe_text``, which writes them as visible escapes instead.

Classification uses stable Unicode general categories (Cc, Cf, Cs, Co, Zl, Zp).
Unassigned code points (Cn) are not classified here because the set changes
with the interpreter's Unicode version.
"""

from __future__ import annotations

import unicodedata

BIDI_CONTROL_CHARACTERS: frozenset[str] = frozenset(
    {
        "\u061c",  # ARABIC LETTER MARK
        "\u200e",  # LEFT-TO-RIGHT MARK
        "\u200f",  # RIGHT-TO-LEFT MARK
        "\u202a",  # LEFT-TO-RIGHT EMBEDDING
        "\u202b",  # RIGHT-TO-LEFT EMBEDDING
        "\u202c",  # POP DIRECTIONAL FORMATTING
        "\u202d",  # LEFT-TO-RIGHT OVERRIDE
        "\u202e",  # RIGHT-TO-LEFT OVERRIDE
        "\u2066",  # LEFT-TO-RIGHT ISOLATE
        "\u2067",  # RIGHT-TO-LEFT ISOLATE
        "\u2068",  # FIRST STRONG ISOLATE
        "\u2069",  # POP DIRECTIONAL ISOLATE
    }
)
ZERO_WIDTH_CHARACTERS: frozenset[str] = frozenset(
    {
        "\u200b",  # ZERO WIDTH SPACE
        "\u200c",  # ZERO WIDTH NON-JOINER
        "\u200d",  # ZERO WIDTH JOINER
        "\u2060",  # WORD JOINER
        "\ufeff",  # ZERO WIDTH NO-BREAK SPACE / BOM
    }
)
UNSAFE_GENERAL_CATEGORIES: frozenset[str] = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})


# Variation selectors and invisible fillers are category Mn and Lo, so the general
# categories above never catch them. A single variation selector after a base
# character is ordinary emoji presentation ("\u2764\ufe0f"); a *run* of them carries
# data no reader can see. Same for fillers: one is typographic padding, a run is a
# carrier. Run length is the discriminator, not the code point.
VARIATION_SELECTOR_RANGES: tuple[tuple[int, int], ...] = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF))
INVISIBLE_FILLER_CHARACTERS: frozenset[str] = frozenset(
    {
        "\u115f",  # HANGUL CHOSEONG FILLER
        "\u3164",  # HANGUL FILLER
        "\uffa0",  # HALFWIDTH HANGUL FILLER
    }
)
INVISIBLE_CARRIER_MIN_RUN = 2
_LAYOUT_WHITESPACE = frozenset("\t\n\r\x0b\x0c")


def unsafe_character_kind(character: str) -> str | None:
    """Classify one code point: ``bidi_control``, ``zero_width``, ``control`` or None."""

    if character in BIDI_CONTROL_CHARACTERS:
        return "bidi_control"
    if character in ZERO_WIDTH_CHARACTERS:
        return "zero_width"
    if unicodedata.category(character) in UNSAFE_GENERAL_CATEGORIES:
        return "control"
    return None


def first_unsafe_character(text: str) -> tuple[int, str, str] | None:
    """Return ``(index, character, kind)`` of the first unsafe code point, if any."""

    for index, character in enumerate(text):
        kind = unsafe_character_kind(character)
        if kind is not None:
            return index, character, kind
    return None


def strip_unsafe_text(text: str, *, max_length: int | None = None) -> str:
    """Return ``text`` as plain display text.

    ASCII whitespace controls (tab, newline, carriage return, vertical tab, form
    feed) become one space each so words stay separated; every other unsafe code
    point is removed. When ``max_length`` is given the result is cut to that many
    code points with a trailing ``...`` marker inside the limit.
    """

    if max_length is not None and max_length < 4:
        raise ValueError("max_length must be at least 4")
    carrier_runs = {start: length for start, length, _kind in invisible_carrier_runs(text)}
    pieces: list[str] = []
    skip_until = 0
    for index, character in enumerate(text):
        if index < skip_until:
            continue
        run_length = carrier_runs.get(index)
        if run_length:
            skip_until = index + run_length
            continue
        if character in "\t\n\r\x0b\x0c":
            pieces.append(" ")
        elif unsafe_character_kind(character) is None:
            pieces.append(character)
    cleaned = "".join(pieces)
    if max_length is not None and len(cleaned) > max_length:
        return cleaned[: max_length - 3] + "..."
    return cleaned


def _is_variation_selector(character: str) -> bool:
    code_point = ord(character)
    return any(low <= code_point <= high for low, high in VARIATION_SELECTOR_RANGES)


def invisible_carrier_runs(text: str) -> list[tuple[int, int, str]]:
    """Return ``(start, length, kind)`` for runs of invisible carrier code points.

    ``kind`` is ``variation_selector`` or ``invisible_filler``. A run shorter than
    ``INVISIBLE_CARRIER_MIN_RUN`` is not reported: one variation selector is how an
    emoji requests presentation, and one filler is ordinary typographic padding.
    """

    runs: list[tuple[int, int, str]] = []
    index = 0
    length = len(text)
    while index < length:
        character = text[index]
        if _is_variation_selector(character):
            kind = "variation_selector"
        elif character in INVISIBLE_FILLER_CHARACTERS:
            kind = "invisible_filler"
        else:
            index += 1
            continue
        end = index + 1
        while end < length:
            candidate = text[end]
            if kind == "variation_selector":
                same_kind = _is_variation_selector(candidate)
            else:
                same_kind = candidate in INVISIBLE_FILLER_CHARACTERS
            if not same_kind:
                break
            end += 1
        if end - index >= INVISIBLE_CARRIER_MIN_RUN:
            runs.append((index, end - index, kind))
        index = end
    return runs


def _strip_unsafe_keeping_layout(text: str) -> str:
    pieces: list[str] = []
    for character in text:
        if character in _LAYOUT_WHITESPACE:
            pieces.append(character)
        elif unsafe_character_kind(character) is None:
            pieces.append(character)
    return "".join(pieces)


def strip_invisible_carriers(text: str) -> str:
    """Remove invisible carriers while preserving document layout.

    Unlike ``strip_unsafe_text`` this keeps tab/newline/carriage-return intact, so
    it is safe for page text and file content whose line structure is evidence.
    """

    if not text:
        return text
    runs = invisible_carrier_runs(text)
    if not runs:
        return _strip_unsafe_keeping_layout(text)
    pieces: list[str] = []
    cursor = 0
    for start, length, _kind in runs:
        pieces.append(_strip_unsafe_keeping_layout(text[cursor:start]))
        cursor = start + length
    pieces.append(_strip_unsafe_keeping_layout(text[cursor:]))
    return "".join(pieces)


_BACKSLASH = chr(92)


def escape_unsafe_text(text: str) -> str:
    """Return ``text`` with every unsafe code point written as a visible escape.

    Nothing is removed. A backslash is doubled and each unsafe code point
    (including a lone surrogate) becomes backslash-``u`` plus four hex digits
    (backslash-``U`` plus eight above U+FFFF), so the result is printable,
    always encodes as strict UTF-8, and still identifies every original
    character unambiguously.
    """

    carrier_runs = {start: length for start, length, _kind in invisible_carrier_runs(text)}
    if _BACKSLASH not in text and first_unsafe_character(text) is None and not carrier_runs:
        return text
    pieces: list[str] = []
    skip_until = 0
    for index, character in enumerate(text):
        if index < skip_until:
            continue
        run_length = carrier_runs.get(index)
        if run_length:
            for offset in range(run_length):
                code_point = ord(text[index + offset])
                if code_point > 0xFFFF:
                    pieces.append(_BACKSLASH + "U" + format(code_point, "08x"))
                else:
                    pieces.append(_BACKSLASH + "u" + format(code_point, "04x"))
            skip_until = index + run_length
            continue
        if character == _BACKSLASH:
            pieces.append(_BACKSLASH * 2)
        elif unsafe_character_kind(character) is not None:
            code_point = ord(character)
            if code_point > 0xFFFF:
                pieces.append(_BACKSLASH + "U" + format(code_point, "08x"))
            else:
                pieces.append(_BACKSLASH + "u" + format(code_point, "04x"))
        else:
            pieces.append(character)
    return "".join(pieces)


__all__ = [
    "BIDI_CONTROL_CHARACTERS",
    "INVISIBLE_CARRIER_MIN_RUN",
    "INVISIBLE_FILLER_CHARACTERS",
    "UNSAFE_GENERAL_CATEGORIES",
    "VARIATION_SELECTOR_RANGES",
    "ZERO_WIDTH_CHARACTERS",
    "escape_unsafe_text",
    "first_unsafe_character",
    "invisible_carrier_runs",
    "strip_invisible_carriers",
    "strip_unsafe_text",
    "unsafe_character_kind",
]
